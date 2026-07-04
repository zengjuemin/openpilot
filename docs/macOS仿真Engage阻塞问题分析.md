# macOS 仿真无法 Engage 问题分析

## 现象

在 macOS 上运行 openpilot MetaDrive 仿真：

- 终端 B（`run_bridge.py`）持续打印 `Ignition: True **Engaged: False**`
- UI 已切到 onroad 摄像头视图，但**无车道线 / 路径 / 速度叠加**
- 按巡航键 `2`（Set）/ `1`（Resume）无法接管，`Engaged` 永远 False

## 诊断方法

engageable 由 `selfdrived` 计算。根因定位靠**实时读取 `selfdriveState` / `onroadEvents`**，而非看日志猜。

诊断脚本（独立进程，SubMaster 订阅关键服务，8 秒采样）：

```python
# scratchpad/diag_engaged.py 核心
from openpilot.cereal import messaging
SERVICES = ['selfdriveState','onroadEvents','controlsState','carState',
            'liveParameters','pandaStates','livePose', ...]
sm = messaging.SubMaster(SERVICES)
# 轮询 8 秒后打印 engageable / alertText / 每服务 valid/alive/freq_ok / NO_ENTRY 事件
```

**运行（必须用 openpilot conda env + PYTHONPATH）：**

```bash
PYTHONPATH=/Users/zengjuemin/Documents/python_workspace/openpilot \
/Users/zengjuemin/miniforge3/envs/openpilot/bin/python \
/path/to/diag_engaged.py
```

## 根因链（从现象到根）

```
modeld 在 macOS 用 CPU 后端（编译期决定，见下）
        │  推理耗时 > 0.8s
        ▼
cameraOdometry 时间戳落后于 locationd 卡尔曼滤波进度 > MAX_FILTER_REWIND_TIME(0.8s)
        │  locationd.py:89  _validate_timestamp 判失败
        ▼
locationd 丢弃 cameraOdometry  →  日志: "Observation cameraOdometry ignored due to failed timing check"
        │  locationd.py:319-321  observation_input_invalid['cameraOdometry'] 累计超阈值
        ▼
critical_service_inputs_valid = False   (locationd.py:331)
inputs_valid = False                    (locationd.py:332)
livePose.inputsOK = False               (locationd.py:241)
        ▼
selfdrived 检测到 inputsOK=False        (selfdrived.py:377-378)
self.events.add(locationdTemporaryError)  ← NO_ENTRY 事件
        ▼
engageable = not events.contains(NO_ENTRY) = False   (selfdrived.py:504)
bridge 自动 engage 分支永不触发          (common.py:180)
active 永远 False → UI 无叠加、车不接管
```

**根中之根（BUILD-TIME 设备选择）：**

`openpilot/selfdrive/modeld/SConscript:36-45` 在编译时选 tinygrad 后端：

```python
available = probe_devices()
if 'CUDA' in available:       tg_backend = 'CUDA'        # 快
elif 'QCOM' in available:     tg_backend = 'QCOM'        # 快
else:                         tg_backend = 'CPU'          # ← macOS 走这里
  tg_flags = f'DEV=CPU' if arch == 'Darwin' else 'DEV=CPU:LLVM'
```

macOS 无 CUDA / QCOM → modeld 强制 CPU。**tinygrad 的 METAL 后端（macOS GPU，可用且快）根本没被检查。** 这是整条链的源头。

## 证据（诊断输出）

```
enabled     : False
active      : False
engageable  : False

Subscriber health:                      ← 除 livePose.inputsOK 字段外全健康
  controlsState    valid=True alive=True freq_ok=True
  carState         valid=True alive=True freq_ok=True
  liveParameters   valid=True alive=True freq_ok=True
  pandaStates      controlsAllowed=True ignition=True   ← panda 放行，非阻塞
  livePose         valid=True alive=True freq_ok=True   ← message valid，但内部 inputsOK=False
  liveCalibration  valid=True alive=True freq_ok=True

NO_ENTRY events (the real blockers):
  - locationdTemporaryError            ← 唯一阻塞源
```

其余所有服务 alive + valid + freq_ok。`pandaStates.controlsAllowed=True`。**唯一 NO_ENTRY = `locationdTemporaryError`**，由 `livePose.inputsOK=False` 触发。

## 已应用修复：方案 B（sim 放宽 gate）

`openpilot/selfdrive/selfdrived/selfdrived.py:377`：

```python
# 改前
if not self.sm['livePose'].inputsOK:
  self.events.add(EventName.locationdTemporaryError)

# 改后
if not self.sm['livePose'].inputsOK and (not SIMULATION or REPLAY):
  self.events.add(EventName.locationdTemporaryError)
```

**依据**：与同文件既有的 sim 放宽模式完全一致——

- `selfdrived.py:379` `paramsdTemporaryError` 已用 `(not SIMULATION or REPLAY)` gate
- `selfdrived.py:425` `modeldLagging` 已用 `not SIMULATION` gate
- `selfdrived.py:445` 初始化门在 `SIMULATION` 下跳过 all_valid 等待

仿真里 pose 质量要求远低于真车，且 CPU 后端导致的 cameraOdometry 延迟是平台限制而非逻辑 bug。此改动**仅影响 SIMULATION**，真车路径（`SIMULATION` 未设）行为不变。

**效果**：sim 下不再因 modeld 慢而阻塞 engage，可正常接管。代价：pose 略旧，控车精度略降（sim 可接受）。

### 追加补丁：selfdrivedLagging（engage 后立即 softDisable）

首次验证时 engage 成功但 2 秒内 softDisable，alert `TAKE CONTROL IMMEDIATELY / System Lagging`，onroadEvents 含 `selfdrivedLagging [noEntry, softDisable]`。

原因：`selfdrived.py:336` `if not REPLAY and self.rk.lagging` —— macOS 上 CPU modeld 抢占核心，selfdrived 100Hz 主循环 avg_dt（100 帧滑动平均，`realtime.py:72-74`）持续超过 interval/0.9，`rk.lagging` 永真。

修复（同款 SIMULATION gate）：

```python
if not REPLAY and not SIMULATION and self.rk.lagging:
  self.events.add(EventName.selfdrivedLagging)
```

伴生的 `cruiseMismatch` 事件无害：其 alert 在 `events.py:465-467` 已被上游注释掉，无 ET，不影响 engage。

### 验证结果（2026-07-04，headless 实测）

diag 采样（engage 命令发出后 ≥20s 两次采样一致）：

```
engageable = True
enabled    = True
state      = enabled
alertText  = '' / ''
```

TTY 不可用时（后台/CI）用 `tools/sim/run_bridge_headless.py` 代替终端 B 手按 2/1（原理：调 `create_bridge()` 后轮询 `bridge.started.value`，再向 queue `put(control_cmd_gen(...))`；macOS spawn 需 `if __name__ == '__main__'` 保护）。完整用法见下文「运行方法」。

## 方案 A（modeld 用 METAL 后端）—— 已尝试，被确定性墙挡住

B 是让 sim 跑起来的最小补丁。理论上根治需让 modeld 在 macOS 上用 GPU（METAL），推理 < 0.8s，cameraOdometry 准时。

### 尝试过程

1. 确认 tinygrad 在本机可用且默认即 METAL：`Device.DEFAULT=METAL`，`available=['METAL','CL','CPU']`。
2. 在 `openpilot/selfdrive/modeld/SConscript:42` 后加 METAL 分支：

   ```python
   elif 'METAL' in available:
     tg_backend = 'METAL'
     tg_flags = f'DEV={tg_backend}'
   ```

3. `scons -j10 openpilot/selfdrive/modeld` 重编。

### 结果

- dmonitoring 小模型 + DM warp：**METAL 编译 + 校验通过**（产物正常生成）。
- **驾驶大模型 `driving_supercombo`：编译通过，JIT 校验失败**：

  ```
  File "compile_modeld.py", line 269
    AssertionError: outputs differ from baseline (seed=42)
  scons: *** driving_tinygrad.pkl.chunkmanifest Error 1
  ```

### 根因：METAL JIT 非确定性

`compile_modeld.py:268` 的校验是**位级精确**（`np.array_equal`，非容差）：

```python
# line 276: 同一 seed=42 跑一次，存 val
# line 282: pickle 重载 JIT 后，同 seed=42 再跑，要求 == val（位级）
match = all(np.array_equal(a, b) for a, b in zip(val, test_val, strict=True))
assert match == expect_match, ...
```

失败 = **METAL 后端同一输入两次跑出不同结果**。典型于 GPU float16 非结合性归约（reduction order 不固定）。QCOM 靠 `NOLOCALS=1 OPENPILOT_HACKS=1` 绕过；METAL 无对应支持。

**commaai 只在 CUDA / QCOM 后端验证过 JIT 确定性，METAL 非官方支持后端。** 这是 openpilot 在 macOS 上的硬限制。

### 失败后果 + 恢复

失败的 METAL 编译**删除了 `driving_tinygrad.pkl` 但未生成新产物** → modeld 无法加载驾驶模型。已回退 SConscript 到 CPU 并重编（`scons ... openpilot/selfdrive/modeld`，CPU 后端），恢复 `driving_tinygrad.pkl`。

### 若仍想推进 A

未验证的方向（均不保证成功）：

- 给 METAL 加 `FLOAT16=1 NOLOCALS=1` 等 flag 试探确定性（QCOM flag 组合的迁移，每次重编数分钟试错）。
- 升级 / 锁定特定 tinygrad 版本看 METAL 确定性是否改善。
- 放宽 `compile_modeld.py:268` 的 `np.array_equal` 为容差比较（`np.allclose`）——**改 openpilot 正确性门，风险高，会导致模型输出可能不可复现**，仅作调试手段，勿提交。

结论：**macOS 上方案 A 不可行（METAL 确定性墙），方案 B 为当前可用解。** 长期可跑方案 C（Linux/Docker，官方 CUDA/CPU 支持）。

## 备选：方案 C（Linux/Docker）

openpilot sim 官方仅 Linux CI 验证。换 Linux/Docker 可避开 macOS 的 msgq 时序、CPU 后端、fork 等所有平台问题，是长期最稳路径。

## 运行方法

### 推荐：单窗口后台版（headless，2026-07-04 验证通过）

`tools/sim/run_bridge_headless.py` 替代终端 B 手按 `2`/`1`：等 world 就绪后自动向 bridge queue 发 cruise Set/Resume。manager 后台、bridge 前台——**一个终端窗口即可**：

```bash
cd /Users/zengjuemin/Documents/python_workspace/openpilot

# 1. openpilot 侧（manager + UI 窗口），后台
SCALE=2 ./openpilot/tools/sim/launch_openpilot.sh > /tmp/sim.log 2>&1 &

# 2. 等 manager 起来后前台跑 headless bridge（world 加载约 1 分钟 + 自动 engage）
sleep 20
OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES PYTHONPATH=$PWD \
  /Users/zengjuemin/miniforge3/envs/openpilot/bin/python \
  openpilot/tools/sim/run_bridge_headless.py
# 依次打印 WORLD RUNNING → sending cruise_* → engage commands sent
```

之后 UI 窗口自动进入 engaged 状态（方向盘图标 + 路径叠加），车自动驾驶。

**键盘控制**：脚本 engage 后检测 stdin —— 前台跑（如上）键盘自动可用，按键与 run_bridge 相同（`1`/`2`/`3` 巡航、`wasd` 手动、`r` 重置、`i` 点火、`q` 退出）；按 `q` 退出 bridge。后台跑（`> log 2>&1 &`，stdin 非 TTY）则为纯 headless、无键盘，适合 CI。**注意按键要敲在这个终端窗口里，不是 UI 窗口**——UI 窗口不接收驾驶按键。

停止：前台按 `q`（或 `pkill -f run_bridge_headless`），再 `pkill -f openpilot.system.manager`。

注意：改了 openpilot 进程代码后必须整体重启：manager **不会**重启死掉的子进程（单杀 selfdrived 会一直红）。

### 备选：交互版（需前台 TTY）

1. 终端 A：`SCALE=2 ./openpilot/tools/sim/launch_openpilot.sh`
2. 终端 B（前台，不能重定向 stdin）：`OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES python -m openpilot.tools.sim.run_bridge`，等 `WORLD RUNNING`，按 `2` 再 `1` engage

### 验证 engage 状态

跑 diag 脚本（SubMaster 采样 8 秒），确认：

```
engageable = True
enabled    = True
state      = enabled
```

## 相关文件索引

| 文件 | 关键行 | 作用 |
|------|--------|------|
| `selfdrive/selfdrived/selfdrived.py` | 377-378 | locationdTemporaryError 触发点（已改） |
| `selfdrive/selfdrived/selfdrived.py` | 336-339 | selfdrivedLagging 触发点（已改，追加补丁） |
| `selfdrive/selfdrived/selfdrived.py` | 355-361 | commIssue catch-all（诊断参考） |
| `common/realtime.py` | 72-74 | `rk.lagging` 判定（avg_dt > interval/0.9） |
| `selfdrive/selfdrived/selfdrived.py` | 504 | `engageable = not events.contains(NO_ENTRY)` |
| `selfdrive/locationd/locationd.py` | 87-92 | `_validate_timestamp`（rewind 阈值判定） |
| `selfdrive/locationd/locationd.py` | 24, 89 | `MAX_FILTER_REWIND_TIME = 0.8s` |
| `selfdrive/locationd/locationd.py` | 330-333 | `inputs_valid` 计算 |
| `selfdrive/modeld/SConscript` | 36-45 | tinygrad 后端选择（方案 A 改这里） |
| `tools/sim/bridge/common.py` | 108-114 | sim 发布 can/pandaStates/相机线程 |
| `tools/sim/bridge/common.py` | 180-182 | bridge 自动 engage 分支 |

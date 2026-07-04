# macOS (Apple Silicon M1) 仿真运行操作

在 macOS M1 上运行 openpilot + MetaDrive 仿真的完整操作步骤。**只需一个终端窗口。**

本文只讲怎么跑。为什么这样跑(根因分析、补丁原理)见 [macOS仿真Engage阻塞问题分析.md](macOS仿真Engage阻塞问题分析.md)。

> 2026-07-04 在 macOS M1 (Darwin 24.6.0) 实测通过:engage 成功、路径叠加显示、持续行驶不断开。

## 前置条件(一次性)

1. **代码**:`macos-sim` 分支(含 6 处 macOS 补丁 + headless 驱动)。master 原版在 macOS 上无法 engage。
2. **conda 环境**:`/Users/zengjuemin/miniforge3/envs/openpilot`(Python 3.12,已装 metadrive)。
3. **编译**(仅首次或改了 C++/模型后):

   ```bash
   cd /Users/zengjuemin/Documents/python_workspace/openpilot
   scons -j$(sysctl -n hw.ncpu)
   ```

   modeld 必须是 **CPU 后端**(默认即是)。不要改成 METAL——tinygrad METAL JIT 非确定性,`compile_modeld.py` 位级校验必失败,且会删掉 `driving_tinygrad.pkl`。

## 启动(单窗口)

```bash
cd /Users/zengjuemin/Documents/python_workspace/openpilot
conda activate openpilot

# 1. openpilot 侧(manager + UI 窗口),后台
SCALE=2 ./openpilot/tools/sim/launch_openpilot.sh > /tmp/sim.log 2>&1 &

# 2. 等 manager 起来,前台跑 bridge(MetaDrive 世界加载约 1 分钟,随后自动 engage)
sleep 20
OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES PYTHONPATH=$PWD \
  python openpilot/tools/sim/run_bridge_headless.py
```

bridge 依次打印:

```
WORLD RUNNING (headless)
sending cruise_down (Set)
sending cruise_up (Resume)
engage commands sent; bridge stays up.
```

之后 UI 窗口进入 engaged 状态:方向盘图标、路径叠加、车自动驾驶。

说明:

- `launch_openpilot.sh` 内部已设 `SIMULATION=1`、`SKIP_FW_QUERY=1`、`FINGERPRINT=HONDA_CIVIC_2022`,并在 Darwin 上自动设 `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES`,无需手动加。
- bridge 命令前的 `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES` **必须保留**(MetaDrive 子进程 fork 后触碰 CoreFoundation,不设会崩)。
- UI 窗口可任意拉伸,内容 letterbox 自适应。

## 键盘控制

bridge **前台**跑时(如上),auto-engage 后键盘自动可用。**按键敲在终端窗口,不是 UI 窗口**:

| 键 | 功能 |
|----|------|
| `1` | Cruise Resume / 加速 |
| `2` | Cruise Set / 减速 |
| `3` | Cruise Cancel |
| `w`/`s` | 手动油门 / 刹车 |
| `a`/`d` | 手动转向 |
| `z`/`x` | 左 / 右转向灯 |
| `i` | 点火开关 |
| `r` | 重置仿真 |
| `q` | 退出 bridge |

bridge 若后台跑(`> /tmp/bridge.log 2>&1 &`,stdin 非 TTY)则为纯 headless、无键盘,适合 CI/无人值守。

## 验证 engage 状态

任意时刻(另开窗口或先 `q` 退出 bridge 前用后台方式跑):

```bash
PYTHONPATH=$PWD python openpilot/tools/sim/diag_engaged.py
```

正常输出:

```
engageable = True
enabled    = True
state      = enabled
alertText  = '' / ''
```

`onroadEvents` 里出现 `cruiseMismatch []` 无害(该 alert 上游已注释,不影响 engage)。

## 停止

```bash
# 前台 bridge:按 q。或:
pkill -f run_bridge_headless
pkill -f openpilot.system.manager
```

## 常见问题

| 现象 | 原因 | 处理 |
|------|------|------|
| 改了 openpilot 进程代码不生效 / 某进程一直挂 | manager **不会**重启死掉的子进程 | 全停(见上)后整体重启,别只杀单个进程 |
| `termios.error: (19, ...)` | 跑了旧版 `run_bridge` 且无 TTY | 用 `run_bridge_headless.py` |
| `RuntimeError: ... bootstrapping phase`(multiprocessing) | macOS 用 spawn,入口缺 `__main__` 保护 | 自写脚本调 `create_bridge()` 时加 `if __name__ == '__main__'` |
| objc fork 崩溃(`+[NSString initialize] may have been in progress...`) | 缺 `OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES` | bridge 命令前加上 |
| engage 后立刻 `TAKE CONTROL IMMEDIATELY / System Lagging` | 跑的是未打补丁的分支 | 切 `macos-sim` 分支重启 |
| `driving_tinygrad.pkl` 丢失 / modeld 起不来 | 尝试过 METAL 编译失败 | `scons openpilot/selfdrive/modeld`(CPU 后端)重新生成 |
| bridge 卡在世界加载 | 首次 MetaDrive 下载/生成地图较慢 | 等 1-2 分钟;超 5 分钟看 `/tmp/bridge.log` |

## 相关文件

| 文件 | 作用 |
|------|------|
| `openpilot/tools/sim/launch_openpilot.sh` | 启动 manager(含 sim 环境变量) |
| `openpilot/tools/sim/run_bridge_headless.py` | bridge 驱动:自动 engage + 前台键盘 |
| `openpilot/tools/sim/diag_engaged.py` | engage 状态诊断(8 秒采样) |
| `docs/macOS仿真Engage阻塞问题分析.md` | 根因分析 + 补丁原理 |

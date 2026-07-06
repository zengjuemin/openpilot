# macOS 仿真手动控制与自动驾驶渲染问题分析

> 调试日期:2026-07-04 ~ 2026-07-06
> 环境:macOS Darwin 24.6.0(M1),MetaDrive 0.4.2.3,panda3d(CocoaGraphicsPipe,GL 4.1 core),Python 3.12
> 分支:`macos-sim`
> 关联文档:[macOS仿真Engage阻塞问题分析.md](./macOS仿真Engage阻塞问题分析.md)、[macOS-M1仿真运行操作.md](./macOS-M1仿真运行操作.md)

## 背景与最终结论

在 macOS 上跑 MetaDrive 仿真,围绕「键盘手动控制」和「openpilot 自动驾驶」暴露出多组问题。本报告记录从症状到根因的完整排查链路与全部修复。

**最终结论(2026-07-05)**:macOS M1 **可以完整仿真自动驾驶**。全部根因共 6 层,逐层修复后实测:车辆自动巡航 vEgo 稳定 11 m/s(≈40 km/h),连续绕圈过弯,转向饱和告警 0/10259 tick,UI 彩色显示,冲出路面后自动重生并自动重新 engage(4 分钟 93% 自驾在线)。第四节的早期「HDR 缺 tonemap」结论**已被三阶段 dump 实验推翻**,修正后的根因链见第四~八节。

**追加结论(2026-07-06)**:第 7 层根因 `map_region_size` 地形裁剪(第十节)修复后,**完整一圈 1988m 连续自驾 0 脱管**,"每圈固定出界+周期性 take control"彻底消失;另修好 pygame 俯视白窗(第十一节)与按 3 无法进手动(第十二节),启动顺序与清场纪律见第十三节。

---

## 一、按 3 取消后 WASD 手动控制无效(已修)

### 症状

engage 状态下按 `3` 取消巡航后,按住 `wasd` 车不动。

### 根因

键盘线程 `keyboard_ctrl.py` 按 `TICK=0.05`(20Hz)发命令;bridge 主循环 `bridge/common.py` 跑 100Hz,**每 tick 把 `throttle/steer/brake_manual` 归零,且 `if not q.empty()` 只读一条**。

结果:键盘每 50ms 发 1 条,bridge 这段时间跑 5 个 tick —— **1 个 tick 读到命令(throttle=1.0),4 个 tick 队列空 → 归零**。送 metadrive 的 gas 变成 `1,0,0,0,0,1,...`,平均占空比 ~20%,脉冲式油门顶不动静止车辆。

engaged 模式正常,是因为 `throttle_op` 来自 `carControl.actuators.accel`,**每 tick 都有稳定值**(openpilot 100Hz 持续写)。

### 排除的错误方向

最近 4 个 commit(`7054d76d` hold-to-repeat、`d994d488` steer ramp、`d9df9087` 加宽 timeout、`c315a5b6` DEBUG_KBD)全在**键盘发送端**打转。发送端没问题(稳定 20Hz),真正短板在**接收端 bridge 不锁存**。

### 修复(`openpilot/tools/sim/bridge/common.py`,未提交)

1. `import time`
2. `__init__` 加 per-channel 锁存:
   ```python
   self.manual = {'throttle': 0., 'brake': 0., 'steer': 0.}
   self.manual_ts = {'throttle': 0., 'brake': 0., 'steer': 0.}
   ```
   类常量 `MANUAL_TIMEOUT = 0.2`
3. 主循环:`if not q.empty()` → `while not q.empty()`(每 tick 排空队列),steer/throttle/brake 命中时写锁存 + 打时间戳;循环尾按通道衰减(idle > 0.2s 归零),再取锁存值。
4. quit 分支加 `self.shutdown()`(因 `break` 现在只退内层 drain,不再退外层 keep_alive)。

**per-channel 超时的理由**:按住 W 时 throttle 持续刷新,但 steer 早松开了。共用一个时间戳会让旧 steer 被 throttle 保活 → 车一直打方向。独立时间戳:哪个通道停发,0.2s 后单独归零。

### 实测

disengaged 状态注入 `throttle_1.0` @20Hz 8 秒 → **vEgo 0.003 → 22.554 m/s**。锁存修复生效。

---

## 二、冲出路面后 sim 整个死掉(已修)

### 症状

`Episode ended! Scenario Index: 0 Reason: out_of_road.` + `visionipc_server.cc: Stopping listener for: camerad`,之后按任何键都没反应。

### 根因

MetaDrive `done_function` 中 `if OUT_OF_ROAD: done=True` **无条件终止 episode**(没有 `out_of_road_done` config 能关;`default_config` 里该 key MISSING)。

链条:车冲出路面 → `terminated=True` → `exit_event` → 整个 bridge 拆掉 → 之后按键全无效。

旁边的 `crash_vehicle_done` / `arrive_dest_done` 等都有 config 开关,**唯独 out_of_road 没有**。

### 修复演进

**第一版**(已撤):monkeypatch `MetaDriveEnv._is_out_of_road → False`,让车冲出去也不终止。**副作用**:车停在路面外空地,top_down 俯视窗口一片空白。

**最终版**(`openpilot/tools/sim/bridge/metadrive/metadrive_process.py`,未提交):撤掉 `_is_out_of_road` patch,改在终止处理分流 —— **非测试模式 `terminated` 时自动 reset 回路面继续开**,而不是拆 bridge 或卡在空地:

```python
if terminated and not test_run:
    # interactive: out_of_road/crash respawns the car on the road and keeps
    # driving, instead of tearing the bridge down (used to) or stranding it in
    # the off-road void (previous _is_out_of_road patch).
    lane_idx_prev = reset()
    start_time = None
elif terminated or ((out_of_lane or timeout) and test_run):
    ...
```

测试模式(`test_run=True`)保持原样终止逻辑,健康测试零影响。

---

## 三、pygame 俯视窗口(已加)

### 配置

`openpilot/tools/sim/bridge/metadrive/metadrive_process.py`(未提交):加 `SIM_RENDER` env 开关。默认关(测试/headless 安全),交互时按需开:

```python
render_topdown = bool(os.environ.get("SIM_RENDER")) and not test_run
...
if render_topdown:
    env.render(mode="top_down", target_agent_heading_up=True, scaling=5)
```

### 依赖

`pygame` 不在默认环境里,需装:`pip install pygame`(已装 2.6.1)。

### 用法

前台 GUI 终端:
```bash
SIM_RENDER=1 PYTHONPATH=$PWD OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES \
  python openpilot/tools/sim/run_bridge_headless.py
```

会弹 pygame 俯视窗口(车居中、跟随相机),`target_agent_heading_up=True` 让车始终朝上。openpilot 前视窗口照常。

### 踩过的坑

- panda3d 在屏 3D 窗口(`should_render=True` / `use_render=True`)在 macOS 上崩溃,不可用 → 改用 pygame top_down
- 缩放 kwargs(scaling/target_vehicle_heading_up)只在**首帧** `env.render` 传才生效,后续帧传被忽略(renderer 首帧锁死)

---

## 四、自动驾驶不动 —— 白帧根因(已修,推翻旧结论)

### 症状

engage 后(`active=True`),无障碍、无告警,但 **accel 恒 -3.50(满刹车),vEgo≈0 不动**。前视画面在出生点几乎纯白(mean≈212, std≈13)。

### 三阶段 dump 定位法(2026-07-05)

在图像链路三个阶段加环境变量钩子,dump 图片+统计:

1. **Stage1** — metadrive 渲染器读回(`get_cam_as_rgb` 输出,即共享内存 `road_image`)
2. **Stage2** — 送 VisionIPC 前(`rgb_to_nv12` 输入/输出)
3. **Stage3** — modeld 收到的帧(独立 VisionIpcClient 抓流,与 modeld 同源)

结果:三阶段统计**逐位一致**(stage1 mean 212/std 13 → stage2/3 Y 199.5/10.0)→ **传输链无损,白帧源头在渲染器**。

同时 dump `scene_tex`(tonemap 前的 HDR float buffer):值域 [0,1]、mean 0.958 —— **HDR buffer 本身就是白的**,且 `ACES(scene_tex)` 的统计与 cpu_texture 输出吻合 → tonemap 链路实际正常。**旧结论「HDR→8bit 缺 tonemap」错误,作废**。

### 真根因 1:terrain shader 编译失败(路面/地形/车道线全白)

对比度拉伸白帧后发现:**路缘石/护栏几何体渲染正常,路面+地形+天空全白** —— MetaDrive 的路面和车道线画在 terrain 上,terrain 用专属 shader(`terrain.vert/frag.glsl`,经 `Terrain.make_render_state` 挂到相机 tag state)。

离屏 GL 探针实锤:

```
GL version: 4.1 Metal - 89.4 (metadrive 在 mac 上主动设 gl-version 4 1 core)
ERROR: terrain.frag.glsl:204: Invalid call of undeclared identifier 'texture2D'
```

`texture2D()` 在 GLSL 330 core 中已废除,Apple 编译器严格拒绝;Linux 驱动宽容所以官方仓库无感。编译失败 → terrain 回退无纹理白色 → 模型看白路 → `modelV2.action.shouldStop=True` 恒真 → 恒刹车。

**修复**(`metadrive_process.py:apply_metadrive_patches`,Darwin 分支):monkeypatch `Terrain.make_render_state`,加载 shader 源码时 `texture2D(` → `texture(`,不动 site-packages。修后路面出沥青纹理+虚线+黄线(std 13→41)。

### 真根因 2:skybox shader 编译失败(天空白+破碎多边形)

terrain 修好后模型仍判停。剩余画面异常:天空纯白+右上角破碎彩色多边形。metadrive 在 mac 分支选 `skybox_mac.vert/frag.glsl`(`#version 120`)—— **GL core profile 拒绝 GLSL 120**;而非 mac 版 `skybox.vert/frag.glsl`(`#version 150`)在 4.1 core 编译正常(探针验证)。metadrive 自设 4.1 core 却给 mac 选 120 shader,自相矛盾。

**修复**:monkeypatch `sky_box_module.is_mac = lambda: False`,让 skybox 走 150 shader。修后蓝天白云正常。

---

## 五、模型"眼睛"花屏 —— NV12 stride 错位(已修)

### 症状

场景画面已完全正常(蓝天/白云/绿草/纹理路面/车道线),但模型 `laneLineProbs≈[0,0,0,0]`、路径只 7m、shouldStop 仍高频 True。

### 定位

在 `modeld.py` 临时 dump warp 后的模型输入张量(2×6×128×256)→ 重组 Y 平面查看:**横向错位噪声,完全无场景结构** —— 典型 stride 花屏。

### 根因

modeld 按 `get_nv12_info(1928,1208)` 的 **Venus 对齐布局**读帧:stride=align(1928,128)=**2048**,y_height=align(1208,32)=1216;而 sim `camerad.py` 用 `create_buffers`(默认 stride=**1928**,零填充)。modeld 每行按 2048 步进读 1928 宽数据 → 每行错位 120 字节 → 模型看到的是"雪花"。真机 camerad 分配的就是 Venus 布局所以真机无此问题。

### 修复(`tools/sim/lib/camerad.py`)

- `create_buffers` → `create_buffers_with_sizes(..., size, stride, stride*y_height)`(用 `get_nv12_info` 的值)
- `rgb_to_nv12` 输出填充到完整 Venus 布局;注意 `VisionIpcServer.send` 断言 `buf.len == len(data)`,必须发满整个 buffer 尺寸

修后 `laneLineProbs` 上升、UI 出现绿色规划轨迹。

---

## 六、纵向 MPC 恒失败 —— BLASFEO x18 寄存器损坏(已修,环境级)

### 症状

模型已看清(绿轨迹正常、shouldStop=False),但 accel 仍恒 -3.5。层层排查:`longitudinalPlan.speeds` 全 0,plannerd 日志刷屏:

```
SQP_RTI: QP solver returned error status 3
```

### 定位

独立复现脚本:干净输入直接调 `LongitudinalMpc.update()` → 100% 失败(status 3/4 = QP 出 NaN),与数据无关 → **库级损坏**。

### 根因

acados pip wheel 的 `libblasfeo.dylib` 目标是 `ARMV8A_ARM_CORTEX_A57`(comma 设备),其手写汇编使用 **x18 寄存器** —— Apple ARM64 ABI 里 x18 为系统保留,内核随时改写 → 计算随机损坏 → QP NaN。这正是 BLASFEO 官方要求 Apple Silicon 用 `ARMV8A_APPLE_M1`/`GENERIC` target 的原因。

### 修复(环境级,重装 pip/conda 环境会丢!)

```bash
git clone https://github.com/giaf/blasfeo.git
cd blasfeo && cmake -B build -DTARGET=ARMV8A_APPLE_M1 -DBUILD_SHARED_LIBS=ON -DCMAKE_BUILD_TYPE=Release
cmake --build build -j8
# panel 几何 D_PS/S_PS=4/4 与 A57 一致,ABI 兼容,可直接替换
LIB=~/miniforge3/envs/openpilot/lib/python3.12/site-packages/acados/install/lib
cp $LIB/libblasfeo.dylib $LIB/libblasfeo.dylib.a57.bak
cp build/libblasfeo.0.1.4.2.dylib $LIB/libblasfeo.dylib
install_name_tool -id @rpath/libblasfeo.dylib $LIB/libblasfeo.dylib
codesign -f -s - $LIB/libblasfeo.dylib
```

修后 MPC status 0、速度规划正常爬升,**车第一次开动:vEgo 稳定 11 m/s 巡航**。

---

## 七、UI 黑白 —— UV 色度系数减半(已修)

### 症状

车能自驾、HUD/绿轨迹彩色,但相机画面近乎灰度。

### 排查

- 发送帧过 `rgb_to_nv12` 再逆变换:草绿/黄线都在 → 数据链路有色度,排除「只发 Y」假设
- UI(raylib `cameraview.py` 非 TICI 路径)shader 做完整 YUV→RGB,官方设计就是彩色

### 根因

上游 `camerad.py:rgb_to_nv12` 的 UV 系数**恰好是标准 BT.601 的一半**(56/37/19 vs 112/74/38)→ 色度饱和度砍半。MetaDrive 场景本身是柔和色,减半后肉眼≈黑白。

### 修复

系数恢复标准 BT.601(112/74/38 与 112/94/18)。UI-shader 同款数学离线验证:饱和度恢复到原图 88%,蓝天白云绿草黄线全彩;模型照常驾驶。

---

## 八、频繁 "turn exceeds steering limit" + 冲出路面(已修)

### 症状

车开起来后弯道频繁报 `steerSaturated`("take control: turn exceeds steering limit"),且反复冲出路面(2 分钟 8 次 out_of_road 重生),重生瞬移伴随 "take control immediately"/"sensor data invalid" 连锁瞬时告警。

### 根因(数据实证)

实测指令 vs 实际:**cmd 最大 59°(方向盘角),act 只 7.3°** —— `metadrive_process.py` 两处量纲错误:

1. 换算比 `steer_ratio = 8`(Civic 实际≈15)
2. 回报给 openpilot 的 `steering_angle` 是**前轮角**,openpilot 当**方向盘角**用 → 控制环以为没转到 → 越推越大 → 饱和告警;而 7.3° 前轮 @11.6 m/s = 21m 半径急转 → 车被甩出路面

### 修复

- `metadrive_process.py`:`steer_ratio` 8→15;回报角 `env.vehicle.steering * MAX_STEERING * steer_ratio`(方向盘角量纲)
- `metadrive_bridge.py`:`create_map(track_size=80)`(弯道半径 120→160m,40km/h 过弯余量)
- `run_bridge_headless.py`:新增 `reengage_watchdog` 线程 —— disengage(如出界重生)3 秒后自动 SET+RESUME,车自动恢复行驶

### 验证

- 转向跟踪:cmd≈act 全程吻合(max 42.6° vs 42.3°)
- 饱和告警:**0 / 10259 tick**(修前 315)
- 4 分钟连续运行:vAvg 10.5 m/s,**93% 时间自驾在线**,3 次出界全部自动恢复

---

## 九、未解之谜:/tmp/visionipc_camerad socket 文件消失(已绕过)

监视器实测:**每次 bridge bind 后 ~1 秒,socket 文件被未知方 unlink**(PRESENT→ABSENT)。server 继续持有 fd,早连上的 client(modeld/UI)不受影响;**晚连的 client 连接失败** → 表现为 UI 相机黑屏(HUD 正常)。

绕过方案(操作顺序纪律):**先起 manager、后起 bridge**,modeld/UI 会在文件存活窗口内连上。深挖需 root 权限 fs_usage 抓 unlink 调用方。

---

## 十、每次都在同一个弯出界 —— map_region_size 地形裁剪(已修,2026-07-06)

### 症状

自动模式下车反复冲出路面:8 次出界 GPS 坐标全部落在**右上弯同一点**(32.75703, -117.2042),9~12 m/s 都出去,降速无效;几何完全相同的左上弯却每次都过。修复前最好成绩:连续自驾 967m(整圈 1988m)。

### 排查链

1. **轨迹回放**(SubMaster 记录 `gpsLocationExternal` → 平面图):车在弯中只走出 ~1/700m 的浅弧(需要 1/240m),**转向不足冲出弯外侧**,非甩尾。
2. **弯前探针**(20Hz 记录 `modelV2.laneLineProbs` / `controlsState.desiredCurvature` / 指令角 / 实际角):
   - 直道段:车道线概率 0.97/0.98,一切正常;
   - **弯口前约 50m 处,4 条车道线概率从 0.98 雪崩到 0.05** —— 模型"失明";
   - 失明后 desiredCurvature 只到 1/1400~1/600,方向盘指令最大 +9.6°,指令=实际(排除控制/饱和问题);
   - 两轮采样逐米复现,失明位置一致 → 确定性感知问题。
3. **坐标换算**(`lib/common.py:from_xy`:lat←metadrive_x/1e5,lon←metadrive_y/1e5,轴序与直觉相反):失明点 = metadrive **y≈466**,出界点 = **y≈535**。
4. **对上号**:metadrive 默认 `map_region_size=1024` → 地形只覆盖 **±512m**,而**路面和车道线全画在地形上**(见第四节 terrain shader)。失败弯正好横跨 y=512 地形边界;track=80 旧地图 y 最大 565 同样跨界 → 同一个弯挂 ✓;1 号弯 y<200 远离边界 → 每次都过 ✓。
5. **A/B 离屏实锤**:同一视点(405,460 朝 +y)分别用 region 1024 / 2048 渲染模型视角 —— 1024:前方 ~50m 路面**断头成绿墙**(地形悬崖);2048:整条弯道+车道线完好。

### 修复(`metadrive_bridge.py`)

```python
map_region_size=2048,   # 默认 1024 只画 ±512m 地形,弯道被裁 → 模型失明
```

配套:`create_map(track_size=120)`(弯半径 160→240m,更充裕)。

### 验证

重启后第一次尝试:**PASS full lap —— 连续自驾 1988m 整圈,0 次脱管,195 秒**(修复前 8 连败)。第三节的周期性 "take control immediately" 重生循环随出界消失而消失。

---

## 十一、pygame 俯视窗全白 + 改全图视角(已修,2026-07-06)

### 根因

第三节的俯视窗用 `target_agent_heading_up=True, scaling=5` 跟车视角:film 2000px ÷ 5 只覆盖 400m。第八节把 track_size 60→80 后地图 bbox 570.5m,出生点落在 film 画布之外 → blit 区域全空 → 纯白窗。

### 修复(`metadrive_process.py`)

改为固定全图视角,同时满足"显示全路径"需求:

```python
env.render(mode="top_down", camera_position=地图bbox中心, scaling=None,  # 自适应
           film_size=(800, 800), screen_size=(800, 800),
           target_agent_heading_up=False,
           text={"pos": f"({x:.1f}, {y:.1f}) m"})   # 左上角实时坐标
```

要点:TopDownRenderer 的 kwargs 只在创建时生效,`env.reset` 会销毁重建 renderer,所以每帧传同一组 kwargs 即可(出界重生后自动恢复同视角)。离屏 `window=False` 渲染验证整环+车标可见。

---

## 十二、按 3 无法切手动 —— 看门狗抢 engage(已修,2026-07-06)

### 根因

第八节加的 `reengage_watchdog` 只认 `engageable && !active`,用户按 3 取消后 3 秒内自动 SET+RESUME 抢回控制 → 永远进不了手动。

### 修复(`run_bridge_headless.py`)

`KeyboardGate` queue 代理:按 **3**(cruise_cancel)→ 挂起看门狗(手动模式锁定);按 **1/2** → 恢复看门狗。副作用(预期):手动模式下出界重生后车停着,按 2、1 交还自驾即可。

注意:键盘要在**启动 bridge 的终端**里按;pygame 窗口聚焦时按键进不了终端,且在 pygame 窗按 ESC 会直接 `sys.exit` 杀掉 metadrive 进程。

---

## 十三、启动顺序定论 + 僵尸 modeld(运维,2026-07-06)

- **正确顺序(clean 环境)**:先起 manager(停在 offroad 主页,此时 **modeld 尚不存在**——它是 onroad 进程)→ 再起 bridge(点火)→ manager 自动拉起 modeld/UI 转 onroad → modeld 在 camerad bind 之后才开始连 VisionIPC,天然避开第九节的 socket 消失竞态。**不要**在起 bridge 前"等 modeld"——死锁。
- **僵尸 modeld 大坑**:`pkill manager/bridge` 杀不掉孤儿 modeld(进程名是 `openpilot.selfdrive.modeld`,不含 manager.py/bridge 关键字)。多个 modeld 同时活着会抢 VisionIPC/共享内存 → UI 黑屏、`modelV2 alive: False`、engage 永远失败。全清命令:

```bash
pkill -9 -f run_bridge_headless; pkill -9 -f "manager.py"; \
pkill -9 -f metadrive; pkill -9 -f "openpilot\."   # 最后这条杀孤儿 modeld 等
# 残余的 multiprocessing spawn_main / resource_tracker 子进程也要 kill -9
```

- 链路健康自检(engage 前必查):`SubMaster(['modelV2']).alive` 为 True 才有戏;False = modeld 没连上相机流,按上面顺序整套重来。

---

## 关键操作事实

- **改任何代码后,manager + bridge 必须一起重启**:bridge 单独重启后 modeld/UI 不会重连 VisionIPC(socket 文件消失,见第九节)。推翻早期「只重启 bridge」经验。
- 重启顺序:先 `pkill -9` 全部 → 起 manager(`FINGERPRINT=HONDA_CIVIC_2022 SIMULATION=1 bash openpilot/tools/sim/launch_openpilot.sh`)→ 等 modeld 起 → 起 bridge(`OBJC_DISABLE_INITIALIZE_FORK_SAFETY=YES PYTHONPATH=$PWD python openpilot/tools/sim/run_bridge_headless.py`,可加 `SIM_RENDER=1` 开 pygame 俯视)。
- kill 全部:`pkill -9 -f run_bridge_headless; pkill -9 -f "system/manager/manager.py"; pkill -9 -f "openpilot\."; pkill -9 -f metadrive`
- 前台 bridge 卡 termios,SIGTERM 无效,要 kill -9 整树。
- 外部脚本注入不进运行中 bridge 的 queue;验证要自己跑 `create_bridge()` 驱动。
- 出界重生期间(env.reset 卡数秒)会闪 "sensor data invalid"/"take control immediately" 瞬时告警,看门狗自动恢复,属预期。

## 关键代码位置

| 文件 | 作用 |
|------|------|
| `openpilot/tools/sim/bridge/metadrive/metadrive_process.py` | terrain/skybox shader 补丁、steer_ratio 修复、out_of_road reset、top_down |
| `openpilot/tools/sim/lib/camerad.py` | Venus NV12 布局 + 全量 BT.601 UV 系数 |
| `openpilot/tools/sim/bridge/metadrive/metadrive_bridge.py` | 地图定义(track_size=120)+ map_region_size=2048 |
| `openpilot/tools/sim/run_bridge_headless.py` | headless 驱动 + 自动 engage + reengage 看门狗 |
| `openpilot/tools/sim/bridge/common.py` | bridge 100Hz 主循环,手动控制锁存 |
| `openpilot/tools/sim/lib/keyboard_ctrl.py` | 键盘 20Hz 发命令 |
| `openpilot/selfdrive/ui/onroad/cameraview.py` | UI 相机渲染(raylib,YUV→RGB shader) |
| `site-packages/acados/install/lib/libblasfeo.dylib` | **已替换为 M1 build**(备份 `.a57.bak`) |
| `metadrive/component/sensors/rgb_camera.py`(site-packages) | PBR/tonemap FilterManager 流程(未改) |

## 仿真路径数据位置

| 数据 | 位置 |
|------|------|
| 地图定义(直道+90°弯循环) | `metadrive_bridge.py:create_map()` |
| 车辆实时位置/朝向/速度 | `metadrive_process.py` vehicle_state → 伪 GPS(基准 32.753, -117.209) |
| 模型规划路径(UI 绿轨迹) | cereal 消息 `modelV2.position`(33 点) |
| 行驶日志(rlog 全消息流) | `~/.comma/media/0/realdata/`,可用 plotjuggler/replay 回放 |

## 当前状态(2026-07-06)

- **自动驾驶整圈跑通**:`PASS full lap —— 1988m 连续自驾,0 次脱管,195 秒`(track_size=120,map_region_size=2048,巡航 ~11 m/s)。不再出界,重生循环与周期性 "take control immediately" 消失。
- pygame 俯视窗:全图固定视角(整条赛道+车+左上角实时坐标)。
- 手动/自动切换:终端按 3 进手动(看门狗挂起),按 1/2 交还自驾。
- 未提交改动:`metadrive_process.py`(shader 补丁+steer 修复+reset+全图俯视+坐标叠加)、`camerad.py`(stride+色度)、`metadrive_bridge.py`(track_size=120+map_region_size=2048)、`run_bridge_headless.py`(看门狗+KeyboardGate)、`bridge/common.py`(手动锁存)。临时 debug 钩子已全部移除。
- 环境级修复:`libblasfeo.dylib` 已替换(**重装环境会丢,按第六节重做**)。
- 遗留:socket 文件 bind 后 ~1s 被 unlink 之谜(第九节)仍未破,但按第十三节启动顺序已不再致伤。

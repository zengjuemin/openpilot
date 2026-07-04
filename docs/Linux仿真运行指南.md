# Linux / Docker 跑 openpilot 仿真指南

## 为什么换 Linux（macOS 的根因回顾）

macOS 上 modeld 被迫走 CPU 后端（`SConscript` 只认 CUDA/QCOM），跑大驾驶模型太慢 → 周期性崩 → controlsd 跟死 → openpilot 退出 onroad → UI 不显示路面 + `System Lagging` 告警。METAL 后端被 tinygrad 确定性墙挡（见 `docs/macOS仿真Engage阻塞问题分析.md`）。

**Linux 上 modeld 走 CUDA（有 N 卡时）→ 推理快、不崩 → 全链路稳定，路面常驻，自动/手动都正常。**

## ⚠️ 硬性前提

| 项 | 要求 | 说明 |
|----|------|------|
| OS | Ubuntu 22.04 / 24.04（jammy / noble） | `op.sh` 仅认这些；其他发行版自行适配 apt |
| GPU | **NVIDIA + CUDA driver**（强烈推荐） | **没 N 卡 = modeld 走 CPU = 跟 macOS 一样崩**。这是稳定性的关键 |
| 显存 | ≥ 4GB | 驾驶模型推理 |
| 内存 | ≥ 16GB | |
| 磁盘 | ≥ 50GB | 含模型 / 子模块 / LFS |

> 无 N 卡的 Linux 机器不解决问题。云上可选带 GPU 的实例（AWS g4/g5、GCP T4、Lambda Labs 等）。

---

## 方案一：原生 Ubuntu（推荐，最省事）

### 1. 装 NVIDIA driver + CUDA

```bash
# Ubuntu 24.04（noble）装最新 driver
sudo apt update
sudo apt install -y nvidia-driver-550
# 重启后验证
nvidia-smi          # 应显示 GPU + CUDA Version
```

### 2. 克隆 openpilot

```bash
git clone https://github.com/commaai/openpilot.git
cd openpilot
```

### 3. 一键安装依赖（官方脚本）

```bash
./tools/op.sh setup
```

这一步会：
- `tools/setup_dependencies.sh`：apt 装编译工具链 / curl / git 等
- 装 `uv`，跑 `uv sync --frozen --all-extras`（建 .venv，装全部 Python 依赖）
- `git submodule update --init --recursive`
- `git lfs pull`（拉模型权重等大文件）

> 完成后 `source .venv/bin/activate` 激活环境（脚本也会自动激活）。

### 4. 编译

```bash
scons -j$(nproc)
```

编译时 `modeld/SConscript` 会探测到 CUDA → modeld 用 CUDA 后端（`DEV=CUDA`），推理走 GPU。

### 5. 装 MetaDrive

MetaDrive 在 `pyproject.toml` 里被注释掉，需手动装：

```bash
pip install "metadrive-simulator @ git+https://github.com/commaai/metadrive.git@minimal"
```

### 6. 跑 sim（两个终端）

```bash
# 终端 A：manager + UI
./openpilot/tools/sim/launch_openpilot.sh

# 终端 B：bridge（等 WORLD RUNNING）
cd openpilot/tools/sim && ./run_bridge.py
```

### 7. 验证 CUDA + 稳定性

```bash
# modeld 后端确认（编译产物里）
grep -i backend openpilot/selfdrive/modeld/models/tg_input_devices.json
# 应见 "CUDA"
```

跑起来后：
- UI 应**稳定显示路面**（不再 blank）
- 无 `System Lagging` / `TAKE CONTROL IMMEDIATELY` 告警刷屏
- 无 `process_not_running: modeld`
- `modeld` 进程持续存活（`ps aux | grep modeld`）

---

## 远程 SSH 运行（机器不在手边）

**难点**：openpilot UI（raylib / OpenGL）要图形显示；`run_bridge.py` 键盘要真实 TTY。SSH 默认两者都没。

MetaDrive 本身 offscreen 不需显示，**唯一要显示的是 openpilot UI 窗口**。

### 通用：tmux 持久化 + 多窗格

SSH 一断进程就死。先开 tmux，所有命令在里面跑：

```bash
ssh user@gpu-server
sudo apt install -y tmux
tmux new -s op          # 进入 tmux 会话
# tmux 内：Ctrl+B 然后 % 开右窗格；Ctrl+B 然后 C 开新窗口
# 断开（保留运行）：Ctrl+B 然后 D；重连：tmux attach -t op
```

终端 A（左窗格）跑 launch，终端 B（右窗格）跑 bridge。SSH 掉了进程不死。

### 方案 A：ssh -X 转发（零配置，先试）

UI 窗口经 X11 转发到你本地。Mac 端先装 X server：

```bash
# Mac 装 Xquartz（一次性）
brew install --cask xquartz && open /Applications/Utilities/XQuartz.app
```

转发 SSH 登录（注意 `-X` 或 `-Y`）：

```bash
ssh -Y user@gpu-server
# 进 openpilot 目录，激活 venv，设 GL 间接渲染
export LIBGL_ALWAYS_INDIRECT=1
./openpilot/tools/sim/launch_openpilot.sh
```

UI 窗口会弹到你 Mac 桌面。bridge 在另一个 `ssh -Y` 会话或 tmux 右窗格跑。

**坑**：OpenGL 经网络转发，**帧率低、可能花屏/崩 GL**。能出画面但卡。能接受就够用，不能接受走方案 B。

### 方案 B：VNC（GPU 本地渲染，只传像素，最顺滑）

UI 在服务器 GPU 上渲染，VNC 只传画面像素到 Mac。性能好，GL 稳。

**B1. 服务器开虚拟显示 + VNC**（无显示器场景）

```bash
sudo apt install -y xorg x11vnc xvfb openbox
# 起一个 1920x1080 虚拟显示
Xvfb :1 -screen 0 1920x1080x24 &
# 或用真实 Xorg 配 headless（用 GPU 渲染更快，需配 xorg.conf IgnoreEDID + Dummy）
x11vnc -display :1 -forever -shared -rfbport 5901 &
# 设密码：x11vnc ... -passwd YOURPW
```

**B2. Mac 连 VNC**

- Mac 自带「屏幕共享」支持 VNC：Finder → 前往 → 连接服务器 → `vnc://gpu-server:5901`
- 或装 RealVNC Viewer / TigerVNC

**B3. VNC 桌面里**开终端跑 launch + bridge（此时 `DISPLAY=:1`）。键盘在 VNC 内的终端，TTY 真实，键位正常。

> 要让 UI 走 GPU 渲染（而非软渲染），需配置 headless Xorg 让 NVIDIA 驱动接管虚拟显示（配 `xorg.conf` + `Option "AllowEmptyInitialConfiguration"`，必要时插 HDMI 欺骗器/虚拟负载让 GPU 进入性能模式）。软渲染 UI 也能用，只是吃 CPU。

### 方案 C：物理显示器 / HDMI 欺骗器 + 坐机器前

最省心。GPU 接显示器（或 HDMI dummy plug），直接在桌面跑，不用任何转发。有条件优先。

### 键盘焦点提醒

- **ssh -X / ssh -Y**：键盘在跑 `run_bridge.py` 的那个 SSH 终端（点一下该终端窗口）。转发到 Mac 的 UI 窗口**不接收键**。
- **VNC**：键盘在 VNC 内跑 bridge 的终端窗口。点 VNC 内那个终端。

### 一次性环境（每个 SSH 会话都要设）

```bash
cd ~/openpilot
source .venv/bin/activate
export LIBGL_ALWAYS_INDIRECT=1   # 仅 ssh -X 需要
```

### 速查决策

| 场景 | 选 |
|------|-----|
| 快速试，能忍卡 | 方案 A（ssh -X）|
| 要顺滑看路面 | 方案 B（VNC）|
| 能坐机器前 | 方案 C（物理屏）|

openpilot **不提供现成 sim 镜像**，需自建。且 sim UI 要图形窗口，需 X11 转发。仅当你坚持隔离环境时用。

### 1. 装 Docker + NVIDIA Container Toolkit

```bash
# Docker
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER && newgrp docker

# NVIDIA Container Toolkit（GPU 直通必需）
distribution=$(. /etc/os-release;echo $ID$VERSION_ID)
curl -s -L https://nvidia.github.io/libnvidia-container/gpgkey | sudo apt-key add -
curl -s -L https://nvidia.github.io/libnvidia-container/$distribution/libnvidia-container.list | \
  sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list
sudo apt update && sudo apt install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker
```

### 2. 写 Dockerfile（在 openpilot 根目录）

```dockerfile
FROM ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates build-essential curl git git-lfs locales sudo \
    libgl1 libglib2.0-0 libegl1 x11-apps && \
    locale-gen en_US.UTF-8
ENV LANG=en_US.UTF-8
WORKDIR /openpilot
COPY . .
RUN ./tools/op.sh setup && scons -j$(nproc) && \
    pip install "metadrive-simulator @ git+https://github.com/commaai/metadrive.git@minimal"
CMD ["/bin/bash"]
```

### 3. 构建 + 跑（GPU + X11 转发）

```bash
# 允许本地 X 连接
xhost +local:docker

# 构建
docker build -t openpilot-sim .

# 跑（--gpus all 直通 GPU，挂 X11 + ipc）
docker run --rm -it --gpus all \
  -e DISPLAY=$DISPLAY \
  -v /tmp/.X11-unix:/tmp/.X11-unix \
  -v $(pwd)/.comma:/root/.comma \
  --ipc=host \
  openpilot-sim
```

容器内再开两个 shell 跑 launch_openpilot.sh + run_bridge.py（或用 tmux）。

> Docker 路线坑多（X11 权限、shm 大小、ipc），非必要优先选方案一。

---

## 速查：macOS 痛点 → Linux 解法

| macOS 症状 | Linux（CUDA）结果 |
|-----------|------------------|
| modeld 周期性崩 | modeld 走 GPU，稳定不崩 |
| `System Lagging` 告警刷屏 | 帧率达标，告警消失 |
| UI 路面时有时无 | 路面常驻 |
| `Engaged` 断续 | 可稳定 engage（无需方案 B 的 sim gate hack）|
| METAL 确定性墙 | 无（CUDA 是官方支持后端）|

## 备注

- 方案 B（`selfdrived.py:377` 的 SIMULATION gate）在 Linux 上**可回退**——CUDA 下 `livePose.inputsOK` 正常为 True，不会触发 `locationdTemporaryError`。保留也无害（仅 sim 生效）。
- 键位、engage 流程与 macOS 一致，见 `docs/项目架构及分析.md` §3.4。
- 无 GPU 的 Linux = 退回 CPU 后端 = 重蹈 macOS 覆辙，别选。

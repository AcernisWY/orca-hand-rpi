# ORCA Hand V1 Feetech Runtime

本仓库提供两种独立运行方案，均适用于 **ORCA Hand V1 左手 + Feetech SCServo 17 舵机 + 摄像头**：

- 树莓派端：树莓派摄像头和树莓派 USB 串口直接运行。
- 电脑端：Ubuntu 虚拟机/物理机摄像头和电脑 USB 串口直接运行，树莓派不参与。

两种方案使用相同的 ORCA 控制源码、飞特适配、视觉跟随和维护工具。

## 树莓派一键安装

在干净的 Raspberry Pi OS / Debian 12 `aarch64` 镜像中执行：

```bash
curl -fsSL https://raw.githubusercontent.com/AcernisWY/orca-hand-rpi/main/bootstrap.sh \
  | ORCA_REPO_URL=https://github.com/AcernisWY/orca-hand-rpi.git bash
```

安装器会安装 Debian 系统包、创建独立虚拟环境、安装仓库内已验证的 aarch64
OpenCV / MediaPipe wheel、自动识别飞特串口，并执行不连接舵机的完整性检查。安装器不会
自动校准、张紧或启动舵机。

也可以手动执行 `git clone` 后运行根目录的 `./install.sh`。

## Ubuntu 电脑一键安装

目标环境为 **Ubuntu 22.04/24.04、x86_64**。先在 VirtualBox 中将 USB 摄像头和 Feetech
串口设备连接到 Ubuntu 虚拟机；摄像头应出现在 `/dev/video0`，串口通常为 `/dev/ttyUSB0`
或 `/dev/ttyACM0`。然后在虚拟机终端执行：

```bash
curl -fsSL https://raw.githubusercontent.com/AcernisWY/orca-hand-rpi/main/bootstrap-pc.sh \
  | ORCA_REPO_URL=https://github.com/AcernisWY/orca-hand-rpi.git bash
```

安装器会安装 Ubuntu 系统包、创建 `~/orca_hand_pc/venv/`、从 PyPI 安装 x86_64
OpenCV/MediaPipe 依赖、加入 `dialout` 用户组，并执行不连接舵机的完整性检查。安装器不会
自动校准、张紧或启动舵机。加入 `dialout` 后需要注销并重新登录，或者重启虚拟机。

如果已经手动下载仓库，也可以执行：

```bash
cd ~/orca_hand_control
./install-pc.sh
```

### VirtualBox 硬件连接

在虚拟机窗口菜单选择 `设备 > USB`，勾选 Feetech USB 串口适配器。摄像头使用 USB 摄像头
时同样勾选对应设备；也可以在 VirtualBox 的摄像头设置中启用虚拟机摄像头。进入 Ubuntu
后检查：

```bash
ls -l /dev/video*
v4l2-ctl --list-devices
ls /dev/ttyUSB* /dev/ttyACM* 2>/dev/null
```

如果摄像头不是 `/dev/video0`，在安装后编辑仓库内的 `orca-hand.env`，例如：

```bash
ORCA_CAMERA=/dev/video2
```

如果有多个串口适配器，可以在 `orca_core/models/v1/orcahand-left/config.yaml` 中把
`port: auto` 改为实际设备，例如 `port: /dev/ttyUSB0`。

## 三项产品功能

### 1. 整手舵机校准

舵机电源和串口接好，确认灵巧手周围没有障碍物：

```bash
cd ~/orca_hand_control
./calibrate_hand.sh
```

该流程会驱动配置中的 17 个舵机寻找机械限位，并保存新的
`orca_core/models/v1/orcahand-left/calibration.yaml`。全程必须观察机构；异常时按
`Ctrl+C`，然后切断舵机电源。未完整结束时，脚本会恢复开始前的校准文件。

### 2. 手动紧线

```bash
./lock_servos.sh start
```

完成手动紧线后，在同一终端按 `Ctrl+C`，程序会释放全部舵机力矩。也可以另开终端执行：

```bash
./lock_servos.sh stop
```

### 3. 手势跟随

```bash
./gesture_follow.sh start
```

树莓派端在浏览器打开 `http://树莓派IP:8090/`；电脑端在虚拟机内打开
`http://127.0.0.1:8090/`。停止并卸力：

```bash
./gesture_follow.sh stop
```

查看状态：

```bash
./orca_hand.sh status
```

三类控制器不能同时运行。任何软件卸力没有生效时，先切断硬件电源，再接触机构。

## 首次成品配置

整手校准只负责每只手的机械限位和舵机行程比例。当前仓库附带的是已验证样机的默认
标定数据，每只新成品都应重新执行整手校准。更换摄像头位置或用户后，还应重新记录拇指
闭合姿态和视觉张开手/握拳标定。

拇指闭合姿态入口：

```bash
./thumb_pose_capture.sh start
```

然后在树莓派端的 `http://树莓派IP:8091/` 或电脑端的 `http://127.0.0.1:8091/` 完成记录。

## 产品边界

- 当前版本只支持 ORCA Hand V1 左手和 Feetech SCServo。
- 树莓派目标环境为 Raspberry Pi 5、Raspberry Pi OS/Debian 12、`aarch64`。
- 电脑端目标环境为 Ubuntu 22.04/24.04、`x86_64`；Windows 主机上的虚拟机必须完成 USB
  摄像头和串口直通。
- ORCA `orca_core` 源码按 MIT 许可证随仓库发布，详见 `product/LICENSE-ORCA-MIT.txt`。
- 完整硬件、参数和依赖清单见 `product/`。

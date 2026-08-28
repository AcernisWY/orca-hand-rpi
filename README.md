# ORCA Hand V1 Feetech Raspberry Pi

树莓派端产品运行包，适用于 **ORCA Hand V1 左手 + Feetech SCServo 17 舵机 + USB 摄像头**。
仓库包含 ORCA 控制源码、飞特适配、视觉手势跟随和维护工具。

## 一键安装

在干净的 Raspberry Pi OS / Debian 12 `aarch64` 镜像中执行：

```bash
curl -fsSL https://raw.githubusercontent.com/AcernisWY/orca-hand-rpi/main/bootstrap.sh \
  | ORCA_REPO_URL=https://github.com/AcernisWY/orca-hand-rpi.git bash
```

安装器会安装 Debian 系统包、创建独立虚拟环境、安装仓库内已验证的 aarch64
OpenCV / MediaPipe wheel、自动识别飞特串口，并执行不连接舵机的完整性检查。安装器不会
自动校准、张紧或启动舵机。

也可以手动执行 `git clone` 后运行根目录的 `./install.sh`。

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

在浏览器打开 `http://树莓派IP:8090/`。停止并卸力：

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

然后在 `http://树莓派IP:8091/` 完成记录。

## 产品边界

- 当前版本只支持 ORCA Hand V1 左手和 Feetech SCServo。
- 目标环境为 Raspberry Pi 5、Debian 12、`aarch64`。
- ORCA `orca_core` 源码按 MIT 许可证随仓库发布，详见 `product/LICENSE-ORCA-MIT.txt`。
- 完整硬件、参数和依赖清单见 `product/`。

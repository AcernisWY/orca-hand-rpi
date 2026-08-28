# ORCA Hand V1 飞特产品运行包

本仓库面向 ORCA Hand V1 左手、Feetech SCServo 17 舵机和摄像头，提供树莓派端与 Ubuntu
电脑端两种独立运行方式。

## 发布内容

- `orca_core/`：ORCA 控制抽象和本地飞特适配源码
- `hand_vision/`、`pi_hand_service.py`：摄像头识别、姿态映射和网页预览
- `calibrate_hand.sh`：整手 17 个舵机自动机械限位校准
- `lock_servos.sh`：保持当前位置，供人工张紧拉线
- `gesture_follow.sh`：启动左手摄像头跟随
- `thumb_pose_capture.sh`：拇指闭合姿态的可选现场记录
- `install.sh`：干净 Debian 镜像安装器
- `install-pc.sh`：Ubuntu x86_64 安装器
- `bootstrap-pc.sh`：Ubuntu x86_64 在线一键安装入口
- `packages/`：已验证的 aarch64 OpenCV / MediaPipe wheel

## 一键安装

仓库地址确定后，用户在干净树莓派中执行：

```bash
git clone <GitHub仓库地址> ~/orca_hand_control
cd ~/orca_hand_control
./install.sh
```

安装器安装 `product/system-packages-rpi.txt` 中的 Debian 包，创建
`~/orca_hand_vision/venv/` 虚拟环境，安装随仓库提供的视觉 wheel，自动识别飞特 USB
串口，并运行不连接舵机的文件、模块和配置校验。

如果硬件尚未连接，安装器会保留 `port: auto`；接好控制器后，三项功能会在启动时自动
发现飞特串口。

## Ubuntu 电脑端安装

电脑端不依赖树莓派。目标环境为 Ubuntu 22.04/24.04、x86_64；摄像头和 Feetech USB
串口都直接连接到电脑或直通到 Ubuntu 虚拟机。VirtualBox 中需要在 `设备 > USB` 勾选
对应的摄像头和串口设备。

在 Ubuntu 终端执行：

```bash
curl -fsSL https://raw.githubusercontent.com/AcernisWY/orca-hand-rpi/main/bootstrap-pc.sh \
  | ORCA_REPO_URL=https://github.com/AcernisWY/orca-hand-rpi.git bash
```

它会创建 `~/orca_hand_pc/venv/`，在线安装 x86_64 Python 依赖，配置 `dialout` 串口权限，
并执行不驱动舵机的完整性检查。首次安装完成后，如果提示用户组变更，请重启虚拟机。
检查设备：

```bash
ls -l /dev/video*
v4l2-ctl --list-devices
ls /dev/ttyUSB* /dev/ttyACM* 2>/dev/null
```

默认摄像头为 `/dev/video0`，默认串口为自动识别；设备名称不同时，编辑
`~/orca_hand_control/orca-hand.env` 或配置文件中的 `port`。

## 推荐首次配置顺序

每一只新成品都应现场执行以下顺序。校准和张紧时必须观察机构，出现卡滞、异响、拉线过紧
或方向异常，立即按 `Ctrl+C` 并切断舵机电源。

1. 接好舵机电源、飞特串口和摄像头。电脑端还要确认 USB 设备已从宿主机直通到虚拟机。
2. 执行 `./calibrate_hand.sh`，完成 17 个舵机限位校准。
3. 执行 `./lock_servos.sh start`，手动张紧拉线；完成后按 `Ctrl+C` 或另开终端执行
   `./lock_servos.sh stop`。
4. 如更换摄像头位置或需要使用新的拇指收拢姿态，执行 `./thumb_pose_capture.sh start`，
   树莓派端在 `http://树莓派IP:8091/`、电脑端在 `http://127.0.0.1:8091/` 完成记录后停止该脚本。
5. 执行 `./gesture_follow.sh start`；树莓派端在 `http://树莓派IP:8090/`，电脑端在
   `http://127.0.0.1:8090/` 验证跟随。

## 日常命令

```bash
cd ~/orca_hand_control
./gesture_follow.sh start
./gesture_follow.sh status
./gesture_follow.sh stop
```

独立锁舵命令：

```bash
./lock_servos.sh start
./lock_servos.sh stop
```

三类控制器不能同时运行。`./orca_hand.sh status` 可以同时查看跟随和锁舵状态。
软件卸力不确定时，先切断硬件电源，再接触机构。

## 标定数据说明

`orca_core/models/v1/orcahand-left/calibration.yaml` 记录每只手的电机限位和行程比例；
`vision_calibration.yaml` 和 `thumb_closed_pose.yaml` 与摄像头安装位置、手势和用户有关。
这些文件可以作为已验证样机默认值随包发布，但新成品不应无条件覆盖现场标定结果。

整手校准脚本在开始前备份 `calibration.yaml`；如果未正常完成，会恢复原文件。

## 运行环境对照

| 运行端 | 一键入口 | Python 环境 | 摄像头 | 串口 |
| --- | --- | --- | --- | --- |
| 树莓派 | `bootstrap.sh` | `~/orca_hand_vision/venv/` | 树莓派 `/dev/video0` | 树莓派 USB |
| Ubuntu 电脑/虚拟机 | `bootstrap-pc.sh` | `~/orca_hand_pc/venv/` | Ubuntu `/dev/video0` | Ubuntu USB |

两套入口不能共用同一时刻运行的灵巧手；一只手只能由一个控制器占用串口。

## 许可和上游

`orca_core` 来源于 [ORCA orca_core](https://github.com/orcahand/orca_core)，按 MIT
许可证随本仓库发布。具体声明见 `LICENSE-ORCA-MIT.txt` 和
`orca_core-upstream-pyproject.toml`。本仓库中的飞特适配、视觉逻辑和产品脚本是本项目的
本地修改，不能宣称为未修改的官方仓库副本。

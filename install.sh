#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TARGET_USER="${SUDO_USER:-${USER:-$(id -un)}}"
TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"
TARGET_HOME="${TARGET_HOME:-$HOME}"
VENV_DIR="${ORCA_VENV:-$TARGET_HOME/orca_hand_vision/venv}"
CONFIG="$ROOT/orca_core/models/v1/orcahand-left/config.yaml"

if [[ "$EUID" -eq 0 && -n "${SUDO_USER:-}" ]]; then
    echo "Run ./install.sh as your normal user, without sudo." >&2
    echo "The installer will request sudo only for Debian packages and dialout." >&2
    exit 1
fi

if [[ "$(uname -m)" != "aarch64" ]]; then
    echo "This release targets Raspberry Pi aarch64; found $(uname -m)." >&2
    exit 1
fi

if [[ ! -f /etc/debian_version ]]; then
    echo "This installer targets Debian-based Raspberry Pi images." >&2
    exit 1
fi

if [[ "$EUID" -eq 0 ]]; then
    SUDO=()
else
    command -v sudo >/dev/null 2>&1 || {
        echo "sudo is required when the installer is not run as root." >&2
        exit 1
    }
    SUDO=(sudo)
fi

echo "Installing Debian runtime packages..."
"${SUDO[@]}" apt-get update
"${SUDO[@]}" apt-get install -y \
    ca-certificates \
    curl \
    git \
    libgl1 \
    libglib2.0-0 \
    libportaudio2 \
    python3-absl \
    python3-certifi \
    python3-dev \
    python3-flatbuffers \
    python3-matplotlib \
    python3-numpy \
    python3-pip \
    python3-serial \
    python3-venv \
    python3-yaml \
    v4l-utils

if ! id "$TARGET_USER" >/dev/null 2>&1; then
    echo "Cannot find target user: $TARGET_USER" >&2
    exit 1
fi

if ! id -nG "$TARGET_USER" | tr ' ' '\n' | grep -qx dialout; then
    echo "Adding $TARGET_USER to dialout for the USB serial adapter..."
    "${SUDO[@]}" usermod -aG dialout "$TARGET_USER"
    DIALOUT_NOTE="Log out and back in once so the dialout group takes effect."
else
    DIALOUT_NOTE="The current user already belongs to dialout."
fi

VENV_PARENT="$(dirname -- "$VENV_DIR")"
mkdir -p "$VENV_PARENT"
if [[ ! -x "$VENV_DIR/bin/python" ]]; then
    python3 -m venv --system-site-packages "$VENV_DIR"
fi
PYTHON="$VENV_DIR/bin/python"

echo "Installing the pinned aarch64 vision wheels..."
shopt -s nullglob
VISION_WHEELS=(
    "$ROOT"/packages/opencv_python_headless-*.whl
    "$ROOT"/packages/mediapipe-*.whl
)
shopt -u nullglob
if [[ "${#VISION_WHEELS[@]}" -ne 2 ]]; then
    echo "Expected MediaPipe and OpenCV wheels under $ROOT/packages." >&2
    exit 1
fi
"$PYTHON" -m pip install --no-index --no-deps "${VISION_WHEELS[@]}"

detect_port() {
    "$PYTHON" - <<'PY'
import serial.tools.list_ports

known_vids = {0x1A86, 0x10C4}
ports = [p.device for p in serial.tools.list_ports.comports() if p.vid in known_vids]
if len(ports) == 1:
    print(ports[0])
    raise SystemExit(0)
PY
}

SERIAL_PORT="$(detect_port || true)"
if [[ -n "$SERIAL_PORT" ]]; then
    echo "Detected Feetech serial adapter: $SERIAL_PORT"
    "$PYTHON" - "$CONFIG" "$SERIAL_PORT" <<'PY'
import os
import sys
import tempfile
from pathlib import Path

import yaml

config_path = Path(sys.argv[1])
port = sys.argv[2]
data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
data["port"] = port
fd, temp_path = tempfile.mkstemp(
    dir=config_path.parent, prefix=".config-", suffix=".yaml"
)
try:
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        yaml.safe_dump(data, stream, sort_keys=False, allow_unicode=False)
    os.replace(temp_path, config_path)
except BaseException:
    try:
        os.unlink(temp_path)
    except FileNotFoundError:
        pass
    raise
PY
else
    echo "No known USB serial adapter detected; config remains in auto mode." >&2
    echo "Connect the hand before running calibration or follow mode." >&2
fi

if [[ ! -f "$ROOT/orca-hand.env" ]]; then
    cat > "$ROOT/orca-hand.env" <<EOF
ORCA_PYTHON=$PYTHON
ORCA_CAMERA=/dev/video0
ORCA_DISPLAY_HOST=
EOF
fi

chmod +x "$ROOT"/*.sh
"$PYTHON" "$ROOT/product/verify_rpi_install.py"

echo
echo "ORCA Hand Raspberry Pi installation complete."
echo "$DIALOUT_NOTE"
echo "Calibration:     cd $ROOT && ./calibrate_hand.sh"
echo "Tendon tension:  cd $ROOT && ./lock_servos.sh start"
echo "Gesture follow:  cd $ROOT && ./gesture_follow.sh start"
echo "Status:          cd $ROOT && ./orca_hand.sh status"

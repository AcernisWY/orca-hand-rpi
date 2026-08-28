#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
TARGET_USER="${SUDO_USER:-${USER:-$(id -un)}}"
TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6)"
TARGET_HOME="${TARGET_HOME:-$HOME}"
VENV_DIR="${ORCA_VENV:-$TARGET_HOME/orca_hand_pc/venv}"

if [[ "$EUID" -eq 0 && -n "${SUDO_USER:-}" ]]; then
    echo "Run ./install-pc.sh as your normal user, without sudo." >&2
    echo "The installer will request sudo only for Debian packages and dialout." >&2
    exit 1
fi

case "$(uname -m)" in
    x86_64|amd64) ;;
    *)
        echo "This release targets Ubuntu/Debian x86_64; found $(uname -m)." >&2
        exit 1
        ;;
esac

if [[ ! -f /etc/debian_version ]]; then
    echo "This installer targets Debian-based Ubuntu virtual machines." >&2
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

echo "Installing Ubuntu/Debian runtime packages..."
"${SUDO[@]}" apt-get update
mapfile -t SYSTEM_PACKAGES < <(awk 'NF && $1 !~ /^#/ {print $1}' "$ROOT/product/system-packages-pc.txt")
"${SUDO[@]}" apt-get install -y "${SYSTEM_PACKAGES[@]}"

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
    python3 -m venv "$VENV_DIR"
fi
PYTHON="$VENV_DIR/bin/python"

echo "Installing the x86_64 vision runtime from PyPI..."
"$PYTHON" -m pip install --upgrade pip
"$PYTHON" -m pip install --only-binary=:all: -r "$ROOT/product/environment/requirements-pc-runtime.txt"

if [[ ! -f "$ROOT/orca-hand.env" ]]; then
    cat > "$ROOT/orca-hand.env" <<EOF
ORCA_PYTHON=$PYTHON
ORCA_CAMERA=/dev/video0
ORCA_DISPLAY_HOST=
EOF
fi

chmod +x "$ROOT"/*.sh
"$PYTHON" "$ROOT/product/verify_pc_install.py"

echo
echo "ORCA Hand Ubuntu PC installation complete."
echo "$DIALOUT_NOTE"
echo "Calibration:     cd $ROOT && ./calibrate_hand.sh"
echo "Tendon tension:  cd $ROOT && ./lock_servos.sh start"
echo "Gesture follow:  cd $ROOT && ./gesture_follow.sh start"
echo "Status:          cd $ROOT && ./orca_hand.sh status"

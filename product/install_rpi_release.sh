#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
RELEASE_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
TARGET_DIR="${1:-$HOME/orca_hand_control}"
FORCE="${2:-}"

if [[ ! -d "$RELEASE_ROOT/app/orca_core" ]]; then
    echo "Run this script from an extracted ORCA Raspberry Pi release." >&2
    exit 1
fi

if [[ -e "$TARGET_DIR/orca_core" && "$FORCE" != "--force" ]]; then
    echo "Target already contains an ORCA installation: $TARGET_DIR" >&2
    echo "Use a new directory or pass --force after backing up device data." >&2
    exit 1
fi

mkdir -p "$TARGET_DIR"
cp -a "$RELEASE_ROOT/app/." "$TARGET_DIR/"
rm -rf "$TARGET_DIR/product"
cp -a "$RELEASE_ROOT/product" "$TARGET_DIR/"

PYTHON="${ORCA_PYTHON:-}"
if [[ -z "$PYTHON" || ! -x "$PYTHON" ]]; then
    for candidate in \
        "$TARGET_DIR/venv/bin/python" \
        "$HOME/orca_hand_vision/venv/bin/python"; do
        if [[ -x "$candidate" ]]; then
            PYTHON="$candidate"
            break
        fi
    done
fi
if [[ -z "$PYTHON" || ! -x "$PYTHON" ]]; then
    echo "No usable Python runtime found. Set ORCA_PYTHON to the product venv." >&2
    exit 1
fi

if [[ ! -f "$TARGET_DIR/orca-hand.env" ]]; then
    printf '%s\n' \
        "ORCA_PYTHON=$PYTHON" \
        "ORCA_CAMERA=/dev/video0" \
        "ORCA_DISPLAY_HOST=$(hostname -I 2>/dev/null | awk '{print $1}')" \
        > "$TARGET_DIR/orca-hand.env"
fi

chmod +x "$TARGET_DIR/"*.sh
"$PYTHON" "$TARGET_DIR/product/verify_rpi_install.py"
echo "Installed to: $TARGET_DIR"
echo "Start: cd $TARGET_DIR && ./gesture_follow.sh start"

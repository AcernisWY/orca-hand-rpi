#!/usr/bin/env bash
set -Eeuo pipefail

REPO_URL="${ORCA_REPO_URL:-https://github.com/AcernisWY/orca-hand-rpi.git}"
REF="${ORCA_REF:-main}"
TARGET_DIR="${ORCA_SOURCE_DIR:-$HOME/orca_hand_control}"

if ! command -v git >/dev/null 2>&1; then
    command -v sudo >/dev/null 2>&1 || {
        echo "sudo is required to install git." >&2
        exit 1
    }
    sudo apt-get update
    sudo apt-get install -y git
fi

if [[ -e "$TARGET_DIR" && ! -d "$TARGET_DIR/.git" ]]; then
    echo "Target exists but is not a Git checkout: $TARGET_DIR" >&2
    exit 1
fi

if [[ -d "$TARGET_DIR/.git" ]]; then
    echo "Using existing checkout: $TARGET_DIR"
else
    git clone --depth 1 --branch "$REF" "$REPO_URL" "$TARGET_DIR"
fi

exec bash "$TARGET_DIR/install-pc.sh"

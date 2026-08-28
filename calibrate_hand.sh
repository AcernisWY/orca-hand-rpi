#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$ROOT/orca_env.sh"

PYTHON="$ORCA_PYTHON"
CONFIG="$ORCA_CONFIG"

if [[ ! -x "$PYTHON" ]]; then
    echo "Python environment not found: $PYTHON" >&2
    echo "Run ./install.sh first." >&2
    exit 1
fi

if pgrep -f "$ROOT/(calibrate_hand|pi_hand_service|manual_tension_hold|thumb_pose_tuner|thumb_pose_capture|middle_mcp_recalibration|thumb_joint_test|finger_joint_test)\.py" >/dev/null 2>&1; then
    echo "Another hand controller is running. Stop it before calibration." >&2
    exit 1
fi

echo "WARNING: this routine moves all 17 servos to their mechanical limits."
echo "Keep the hand clear, observe every joint, and press Ctrl+C to abort."
exec "$PYTHON" "$ROOT/calibrate_hand.py" --config "$CONFIG" "$@"

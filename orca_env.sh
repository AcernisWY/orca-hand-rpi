#!/usr/bin/env bash

ORCA_SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
ORCA_ENV_FILE="${ORCA_ENV_FILE:-$ORCA_SCRIPT_DIR/orca-hand.env}"
if [[ -f "$ORCA_ENV_FILE" ]]; then
    # shellcheck disable=SC1090
    source "$ORCA_ENV_FILE"
fi

ORCA_ROOT="${ORCA_ROOT:-$ORCA_SCRIPT_DIR}"
ORCA_PYTHON="${ORCA_PYTHON:-$ORCA_ROOT/venv/bin/python}"

ORCA_CONFIG="${ORCA_CONFIG:-$ORCA_ROOT/orca_core/models/v1/orcahand-left/config.yaml}"
ORCA_MODEL="${ORCA_MODEL:-$ORCA_ROOT/hand_landmarker.task}"
ORCA_CAMERA="${ORCA_CAMERA:-/dev/video0}"
ORCA_VISION_CALIBRATION="${ORCA_VISION_CALIBRATION:-$ORCA_ROOT/vision_calibration.yaml}"
ORCA_DIAGNOSTIC_LOG="${ORCA_DIAGNOSTIC_LOG:-$ORCA_ROOT/vision_diagnostics.jsonl}"
ORCA_THUMB_CLOSED_POSE="${ORCA_THUMB_CLOSED_POSE:-$ORCA_ROOT/thumb_closed_pose.yaml}"
if [[ -z "${ORCA_DISPLAY_HOST:-}" ]]; then
    ORCA_DISPLAY_HOST="$(hostname -I 2>/dev/null | awk '{print $1}')"
fi
ORCA_DISPLAY_HOST="${ORCA_DISPLAY_HOST:-localhost}"
ORCA_RUN_DIR="${ORCA_RUN_DIR:-$ORCA_ROOT/run}"

export ORCA_ROOT ORCA_PYTHON ORCA_CONFIG ORCA_MODEL ORCA_CAMERA
export ORCA_VISION_CALIBRATION ORCA_DIAGNOSTIC_LOG ORCA_THUMB_CLOSED_POSE
export ORCA_DISPLAY_HOST ORCA_RUN_DIR

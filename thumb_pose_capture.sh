#!/usr/bin/env bash
set -Eeuo pipefail

source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/orca_env.sh"

ROOT="$ORCA_ROOT"
PYTHON="$ORCA_PYTHON"
CONFIG="$ORCA_CONFIG"
RUN_DIR="$ORCA_RUN_DIR"
CAPTURE_PID="$RUN_DIR/thumb_pose_capture.pid"
FOLLOW_PID="$RUN_DIR/gesture_follow.pid"
CAPTURE_LOG="$ROOT/thumb_pose_capture.log"
LOCK_FILE="$RUN_DIR/thumb_pose_capture.lock"

mkdir -p "$RUN_DIR"

pid_is_running() {
    local pid_file="$1"
    [[ -f "$pid_file" ]] || return 1
    local pid
    pid="$(tr -d '[:space:]' < "$pid_file")"
    [[ "$pid" =~ ^[0-9]+$ ]] || return 1
    kill -0 "$pid" 2>/dev/null
}

find_capture_pid() {
    if pid_is_running "$CAPTURE_PID"; then
        tr -d '[:space:]' < "$CAPTURE_PID"
        return 0
    fi
    pgrep -f "$ROOT/(thumb_pose_capture|thumb_pose_tuner).py" | head -n 1
}

find_follow_pid() {
    if pid_is_running "$FOLLOW_PID"; then
        tr -d '[:space:]' < "$FOLLOW_PID"
        return 0
    fi
    pgrep -f "$ROOT/pi_hand_service.py.*--port 8090.*--enable-hand" | head -n 1
}

wait_for_exit() {
    local pid="$1"
    for _ in $(seq 1 120); do
        if ! kill -0 "$pid" 2>/dev/null; then
            return 0
        fi
        sleep 0.5
    done
    echo "Thumb pose capture did not exit within 60 seconds." >&2
    return 1
}

start_capture() {
    local pid
    pid="$(find_capture_pid || true)"
    if [[ -n "$pid" ]]; then
        echo "Thumb pose capture is already running: http://$ORCA_DISPLAY_HOST:8091/"
        return 0
    fi
    if find_follow_pid >/dev/null 2>&1; then
        echo "Gesture follow is running. Stop it with ./gesture_follow.sh stop first." >&2
        return 1
    fi
    if pgrep -f "$ROOT/(manual_tension_hold|thumb_joint_test|finger_joint_test|thumb_calibration_web).py" >/dev/null 2>&1; then
        echo "Another hand controller is active. Stop it first." >&2
        return 1
    fi

    setsid -f "$PYTHON" "$ROOT/thumb_pose_tuner.py" \
        --host 0.0.0.0 \
        --port 8091 \
        --config "$CONFIG" \
        --output "$ROOT/thumb_closed_pose.yaml" \
        --pid-file "$CAPTURE_PID" \
        --step-deg 2 \
        --max-current 150 \
        > "$CAPTURE_LOG" 2>&1 < /dev/null

    for _ in $(seq 1 120); do
        pid="$(find_capture_pid || true)"
        if [[ -n "$pid" ]] && curl -fsS http://127.0.0.1:8091/status >/dev/null 2>&1; then
            echo "Thumb pose capture started: http://$ORCA_DISPLAY_HOST:8091/"
            return 0
        fi
        sleep 0.25
    done
    echo "Thumb pose capture failed to start. Check $CAPTURE_LOG" >&2
    return 1
}

stop_capture() {
    local pid
    pid="$(find_capture_pid || true)"
    if [[ -n "$pid" ]]; then
        kill -TERM "$pid"
        wait_for_exit "$pid"
    fi
    rm -f "$CAPTURE_PID"
    "$PYTHON" "$ROOT/torque_off.py" --config "$CONFIG"
    echo "Thumb pose capture stopped; motors released."
}

show_status() {
    local pid
    pid="$(find_capture_pid || true)"
    if [[ -n "$pid" ]]; then
        echo "thumb_pose_capture: running (PID $pid)"
        curl -fsS http://127.0.0.1:8091/status || true
        echo
    else
        echo "thumb_pose_capture: stopped"
    fi
}

usage() {
    cat <<EOF
Usage: $0 {start|stop|status}

  start   Start the torque-free thumb pose capture page on port 8091.
  stop    Stop capture and release all motor torque.
  status  Show capture status.
EOF
}

case "${1:-}" in
    start)
        flock --close "$LOCK_FILE" "$0" _start
        ;;
    _start)
        start_capture
        ;;
    stop)
        flock --close "$LOCK_FILE" "$0" _stop
        ;;
    _stop)
        stop_capture
        ;;
    status)
        show_status
        ;;
    *)
        usage
        exit 2
        ;;
esac

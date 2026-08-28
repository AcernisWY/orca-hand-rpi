#!/usr/bin/env bash
set -Eeuo pipefail

source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/orca_env.sh"

ROOT="$ORCA_ROOT"
PYTHON="$ORCA_PYTHON"
CONFIG="$ORCA_CONFIG"
MODEL="$ORCA_MODEL"
CAMERA="$ORCA_CAMERA"
VISION_CALIBRATION="$ORCA_VISION_CALIBRATION"
DIAGNOSTIC_LOG="$ORCA_DIAGNOSTIC_LOG"
THUMB_POSE="$ORCA_THUMB_CLOSED_POSE"
RUN_DIR="$ORCA_RUN_DIR"
FOLLOW_PID="$RUN_DIR/gesture_follow.pid"
HOLD_PID="$RUN_DIR/manual_tension_hold.pid"
FOLLOW_LOG="$ROOT/pi_hand_service.log"
LOCK_FILE="$RUN_DIR/gesture_follow.lock"

mkdir -p "$RUN_DIR"

pid_is_running() {
    local pid_file="$1"
    [[ -f "$pid_file" ]] || return 1
    local pid
    pid="$(tr -d '[:space:]' < "$pid_file")"
    [[ "$pid" =~ ^[0-9]+$ ]] || return 1
    kill -0 "$pid" 2>/dev/null
}

find_follow_pid() {
    if pid_is_running "$FOLLOW_PID"; then
        tr -d '[:space:]' < "$FOLLOW_PID"
        return 0
    fi
    pgrep -f "$ROOT/pi_hand_service.py.*--port 8090.*--enable-hand" | head -n 1
}

find_hold_pid() {
    if pid_is_running "$HOLD_PID"; then
        tr -d '[:space:]' < "$HOLD_PID"
        return 0
    fi
    pgrep -f "$ROOT/manual_tension_hold.py" | head -n 1
}

wait_for_exit() {
    local pid="$1"
    local label="$2"
    for _ in $(seq 1 600); do
        if ! kill -0 "$pid" 2>/dev/null; then
            return 0
        fi
        sleep 0.1
    done
    echo "$label did not exit within 60 seconds." >&2
    echo "Do not force-kill it while motors may be powered; use hardware power-off if needed." >&2
    return 1
}

stop_follow() {
    local pid
    pid="$(find_follow_pid || true)"
    if [[ -z "$pid" ]]; then
        rm -f "$FOLLOW_PID"
        return 0
    fi
    kill -TERM "$pid"
    wait_for_exit "$pid" "Gesture follow service"
    rm -f "$FOLLOW_PID"
}

start_follow() {
    local existing_pid
    existing_pid="$(find_follow_pid || true)"
    if [[ -n "$existing_pid" ]]; then
        echo "Gesture follow is already running: http://$ORCA_DISPLAY_HOST:8090/"
        return 0
    fi
    if find_hold_pid >/dev/null 2>&1; then
        echo "Manual tension hold is active. Stop it with ./lock_servos.sh stop first." >&2
        return 1
    fi
    if pgrep -f "$ROOT/(thumb_pose_capture|thumb_pose_tuner).py" >/dev/null 2>&1; then
        echo "Thumb pose capture is active. Stop it with ./thumb_pose_capture.sh stop first." >&2
        return 1
    fi
    if pgrep -f "$ROOT/(thumb_joint_test|finger_joint_test|thumb_calibration_web).py" >/dev/null 2>&1; then
        echo "A test or calibration controller is using the hand. Stop it first." >&2
        return 1
    fi

    setsid -f "$PYTHON" "$ROOT/pi_hand_service.py" \
        --camera "$CAMERA" \
        --host 0.0.0.0 \
        --port 8090 \
        --enable-hand \
        --handedness Left \
        --model "$MODEL" \
        --vision-calibration "$VISION_CALIBRATION" \
        --diagnostic-log "$DIAGNOSTIC_LOG" \
        --thumb-closed-pose "$THUMB_POSE" \
        --send-hz 20 \
        --smoothing 0.35 \
        --max-step-deg 6 \
        > "$FOLLOW_LOG" 2>&1 < /dev/null

    local pid=""
    for _ in $(seq 1 100); do
        pid="$(pgrep -f "$ROOT/pi_hand_service.py.*--port 8090.*--enable-hand" | head -n 1 || true)"
        if [[ -n "$pid" ]] && curl -fsS http://127.0.0.1:8090/status >/dev/null 2>&1; then
            printf '%s\n' "$pid" > "$FOLLOW_PID"
            echo "Gesture follow started: http://$ORCA_DISPLAY_HOST:8090/"
            return 0
        fi
        sleep 0.1
    done
    echo "Gesture follow failed to start. Check $FOLLOW_LOG" >&2
    return 1
}

show_status() {
    local pid
    pid="$(find_follow_pid || true)"
    if [[ -n "$pid" ]]; then
        echo "gesture_follow: running (PID $pid)"
        curl -fsS http://127.0.0.1:8090/status || true
        echo
    else
        echo "gesture_follow: stopped"
    fi
}

usage() {
    cat <<EOF
Usage: $0 {start|stop|restart|status}

  start    Start camera gesture following on port 8090.
  stop     Stop gesture following and release all motor torque.
  restart  Restart gesture following with the saved parameters.
  status   Show the gesture-following process and web status.
EOF
}

command="${1:-}"
case "$command" in
    start)
        flock --close "$LOCK_FILE" "$0" _start
        ;;
    _start)
        start_follow
        ;;
    stop)
        flock --close "$LOCK_FILE" "$0" _stop
        ;;
    _stop)
        stop_follow
        "$PYTHON" "$ROOT/torque_off.py" --config "$CONFIG"
        echo "Gesture follow stopped; motors released."
        ;;
    restart)
        flock --close "$LOCK_FILE" "$0" _restart
        ;;
    _restart)
        stop_follow
        "$PYTHON" "$ROOT/torque_off.py" --config "$CONFIG"
        start_follow
        ;;
    status)
        show_status
        ;;
    *)
        usage
        exit 2
        ;;
esac

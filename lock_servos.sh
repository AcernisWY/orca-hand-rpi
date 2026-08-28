#!/usr/bin/env bash
set -Eeuo pipefail

source "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/orca_env.sh"

ROOT="$ORCA_ROOT"
PYTHON="$ORCA_PYTHON"
CONFIG="$ORCA_CONFIG"
RUN_DIR="$ORCA_RUN_DIR"
FOLLOW_PID="$RUN_DIR/gesture_follow.pid"
HOLD_PID="$RUN_DIR/manual_tension_hold.pid"
LOCK_FILE="$RUN_DIR/lock_servos.lock"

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
    for _ in $(seq 1 100); do
        if ! kill -0 "$pid" 2>/dev/null; then
            return 0
        fi
        sleep 0.1
    done
    echo "Manual tension hold did not exit within 10 seconds." >&2
    echo "If the hand remains powered, disconnect its power immediately." >&2
    return 1
}

stop_hold() {
    local pid
    pid="$(find_hold_pid || true)"
    if [[ -z "$pid" ]]; then
        rm -f "$HOLD_PID"
        return 0
    fi
    kill -TERM "$pid"
    wait_for_exit "$pid"
    rm -f "$HOLD_PID"
}

start_hold() {
    local follow_pid
    follow_pid="$(find_follow_pid || true)"
    if [[ -n "$follow_pid" ]]; then
        echo "Gesture follow is running (PID $follow_pid). Stop it with ./gesture_follow.sh stop first." >&2
        return 1
    fi
    if find_hold_pid >/dev/null 2>&1; then
        echo "Servo lock is already running. Press Ctrl+C in its terminal or run ./lock_servos.sh stop." >&2
        return 0
    fi
    if pgrep -f "$ROOT/(thumb_pose_capture|thumb_pose_tuner).py" >/dev/null 2>&1; then
        echo "Thumb pose capture is active. Stop it with ./thumb_pose_capture.sh stop first." >&2
        return 1
    fi
    if pgrep -f "$ROOT/(thumb_joint_test|finger_joint_test|thumb_calibration_web).py" >/dev/null 2>&1; then
        echo "A test or calibration controller is using the hand. Stop it first." >&2
        return 1
    fi

    echo "Locking all motors at their current positions."
    echo "Manually tighten the tendons, then press Ctrl+C to release all motors."
    exec "$PYTHON" "$ROOT/manual_tension_hold.py" \
        --config "$CONFIG" \
        --pid-file "$HOLD_PID"
}

show_status() {
    local hold_pid follow_pid
    hold_pid="$(find_hold_pid || true)"
    follow_pid="$(find_follow_pid || true)"
    if [[ -n "$hold_pid" ]]; then
        echo "lock_servos: running (PID $hold_pid)"
    else
        echo "lock_servos: stopped"
    fi
    if [[ -n "$follow_pid" ]]; then
        echo "gesture_follow: running (PID $follow_pid)"
    else
        echo "gesture_follow: stopped"
    fi
}

usage() {
    cat <<EOF
Usage: $0 {start|stop|status}

  start    Lock all servos at their current positions for manual tensioning.
           Press Ctrl+C after tensioning to release torque.
  stop     Stop the lock and release all motor torque.
  status   Show the lock and gesture-following processes.
EOF
}

command="${1:-}"
case "$command" in
    start)
        flock --close "$LOCK_FILE" "$0" _start
        ;;
    _start)
        start_hold
        ;;
    stop)
        flock --close "$LOCK_FILE" "$0" _stop
        ;;
    _stop)
        stop_hold
        "$PYTHON" "$ROOT/torque_off.py" --config "$CONFIG"
        echo "Servo lock stopped; motors released."
        ;;
    status)
        show_status
        ;;
    *)
        usage
        exit 2
        ;;
esac

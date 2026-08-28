#!/usr/bin/env bash
set -euo pipefail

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
LOCK_FILE="$RUN_DIR/controller.lock"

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
    for _ in $(seq 1 100); do
        if ! kill -0 "$pid" 2>/dev/null; then
            return 0
        fi
        sleep 0.1
    done
    echo "$label did not exit within 10 seconds." >&2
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

stop_hold() {
    local pid
    pid="$(find_hold_pid || true)"
    if [[ -z "$pid" ]]; then
        rm -f "$HOLD_PID"
        return 0
    fi
    kill -TERM "$pid"
    wait_for_exit "$pid" "Manual tension hold"
    rm -f "$HOLD_PID"
}

start_follow() {
    if find_follow_pid >/dev/null 2>&1; then
        echo "Gesture follow is already running: http://$ORCA_DISPLAY_HOST:8090/"
        return 0
    fi
    if find_hold_pid >/dev/null 2>&1; then
        echo "Manual tension hold is active. Run '$0 release' first." >&2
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
        --send-hz 15 \
        --smoothing 0.25 \
        --max-step-deg 4 \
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
    local follow_pid hold_pid
    follow_pid="$(find_follow_pid || true)"
    hold_pid="$(find_hold_pid || true)"
    if [[ -n "$follow_pid" ]]; then
        echo "gesture_follow: running (PID $follow_pid)"
        curl -fsS http://127.0.0.1:8090/status || true
        echo
    else
        echo "gesture_follow: stopped"
    fi
    if [[ -n "$hold_pid" ]]; then
        echo "manual_tension_hold: running (PID $hold_pid)"
    else
        echo "manual_tension_hold: stopped"
    fi
}

release_all() {
    stop_hold
    stop_follow
    "$PYTHON" "$ROOT/torque_off.py" --config "$CONFIG"
}

run_tension_hold() {
    stop_follow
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

usage() {
    cat <<EOF
Usage: $0 {start|stop|restart|status|tension|release}

  start    Start camera gesture following on port 8090.
  stop     Stop gesture following and release torque.
  restart  Restart gesture following with the saved parameters.
  status   Show follow/tension process and web status.
  tension  Stop following, lock all motors, and wait for Ctrl+C.
  release  Stop all managed controllers and disable all motor torque.
EOF
}

command="${1:-}"
case "$command" in
    start)
        flock "$LOCK_FILE" bash -c "'$0' _start"
        ;;
    _start)
        start_follow
        ;;
    stop)
        flock "$LOCK_FILE" bash -c "'$0' _stop"
        ;;
    _stop)
        stop_follow
        "$PYTHON" "$ROOT/torque_off.py" --config "$CONFIG"
        echo "Gesture follow stopped; motors released."
        ;;
    restart)
        flock "$LOCK_FILE" bash -c "'$0' _restart"
        ;;
    _restart)
        stop_follow
        start_follow
        ;;
    status)
        show_status
        ;;
    tension)
        run_tension_hold
        ;;
    release)
        flock "$LOCK_FILE" bash -c "'$0' _release"
        ;;
    _release)
        release_all
        ;;
    *)
        usage
        exit 2
        ;;
esac

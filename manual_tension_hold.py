"""Lock the ORCA motors at their current positions for manual tendon tensioning."""

from __future__ import annotations

import argparse
import os
import os
import signal
import threading
from pathlib import Path

from orca_core import OrcaHand


PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
from orca_core.hardware.feetech_client import FeetechClient
from orca_core.utils.utils import auto_detect_port, find_single_usb_serial_port


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        default=os.path.join(
            PROJECT_ROOT, "orca_core", "models", "v1", "orcahand-left", "config.yaml"
        ),
    )
    parser.add_argument(
        "--pid-file",
        default=os.path.join(PROJECT_ROOT, "run", "manual_tension_hold.pid"),
    )
    args = parser.parse_args()

    stop_event = threading.Event()

    def request_stop(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, request_stop)

    hand = OrcaHand(config_path=args.config)
    expected_ids = list(hand.config.motor_ids)
    scan_port = hand.config.port
    if scan_port == "auto":
        scan_port = auto_detect_port("feetech") or find_single_usb_serial_port()
    if not scan_port:
        raise RuntimeError("No USB serial adapter found")
    found = FeetechClient.scan_for_motors(
        scan_port,
        (min(expected_ids), max(expected_ids)),
        [hand.config.baudrate],
    )
    found_ids = sorted(item["id"] for item in found)
    missing_ids = sorted(set(expected_ids) - set(found_ids))
    if missing_ids:
        raise RuntimeError("Missing motor IDs: {} (detected {})".format(missing_ids, found_ids))

    success, message = hand.connect(interactive=False)
    if not success:
        raise RuntimeError(message)
    if not hand.calibrated:
        hand.disconnect()
        raise RuntimeError("ORCA hand is not calibrated")

    pid_path = Path(args.pid_file)
    pid_path.parent.mkdir(parents=True, exist_ok=True)
    pid_path.write_text(str(os.getpid()) + "\n", encoding="ascii")

    phase_lock = threading.Lock()
    phase = {"value": "preparing"}

    def progress(event):
        if event.get("event") != "phase":
            return
        with phase_lock:
            phase["value"] = event.get("phase", "unknown")
        print("Tension phase: {}".format(phase["value"]), flush=True)

    try:
        hand.disable_torque()
        current_positions = hand.get_joint_position().as_dict()
        if any(value is None for value in current_positions.values()):
            raise RuntimeError("Unable to read every joint position before locking")
        hand.set_joint_positions(current_positions, num_steps=1)
        hand.tension(
            move_motors=False,
            blocking=False,
            progress_callback=progress,
        )

        while not stop_event.wait(0.1):
            if not hand.task_running:
                break
            with phase_lock:
                current_phase = phase["value"]
            if current_phase == "holding":
                print(
                    "All motors are locked at the current position. "
                    "Tighten tendons now; press Ctrl+C to release.",
                    flush=True,
                )
                with phase_lock:
                    phase["value"] = "holding-reported"
    finally:
        hand.stop_task(timeout=5.0)
        hand.disable_torque()
        hand.disconnect()
        try:
            if pid_path.read_text(encoding="ascii").strip() == str(os.getpid()):
                pid_path.unlink()
        except FileNotFoundError:
            pass
        print("All motors released.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

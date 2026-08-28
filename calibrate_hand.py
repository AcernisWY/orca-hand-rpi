"""Run the complete ORCA V1 hand servo calibration routine."""

from __future__ import annotations

import argparse
import shutil
import signal
from datetime import datetime
from pathlib import Path

from orca_core import OrcaHand
from orca_core.hardware.feetech_client import FeetechClient
from orca_core.utils.utils import auto_detect_port, find_single_usb_serial_port


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG = (
    PROJECT_ROOT / "orca_core" / "models" / "v1" / "orcahand-left" / "config.yaml"
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Drive every configured joint to its mechanical limits and save "
            "motor limits and joint ratios. Observe the hand throughout."
        )
    )
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument(
        "--skip-wrist",
        action="store_true",
        help="Keep the saved wrist limits instead of recalibrating the wrist.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    stop_requested = False
    hand = None
    completed = False

    def request_stop(_signum, _frame):
        nonlocal stop_requested
        stop_requested = True
        if hand is not None:
            hand._task_stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    hand = OrcaHand(config_path=args.config)
    calibration_path = Path(hand.config.calibration_path)
    backup_path = calibration_path.with_name(
        calibration_path.name
        + ".bak-before-full-calibration-"
        + datetime.now().strftime("%Y%m%d-%H%M%S")
    )
    shutil.copy2(calibration_path, backup_path)

    expected_ids = list(hand.config.motor_ids)
    scan_port = hand.config.port
    if scan_port == "auto":
        scan_port = auto_detect_port("feetech") or find_single_usb_serial_port()
    if not scan_port:
        raise RuntimeError(
            "No USB serial adapter found. Connect the Feetech controller first."
        )
    found = FeetechClient.scan_for_motors(
        scan_port,
        (min(expected_ids), max(expected_ids)),
        [hand.config.baudrate],
    )
    found_ids = sorted(item["id"] for item in found)
    missing_ids = sorted(set(expected_ids) - set(found_ids))
    if missing_ids:
        raise RuntimeError(
            "Missing motor IDs: {} (detected {}). Check power and wiring.".format(
                missing_ids, found_ids
            )
        )

    success, message = hand.connect(interactive=False)
    if not success:
        raise RuntimeError(message)

    def progress(event):
        event_name = event.get("event")
        if event_name == "calibration_started":
            print(
                "Calibration started: {} steps, joints {}".format(
                    event.get("steps"), ", ".join(event.get("joints", []))
                ),
                flush=True,
            )
        elif event_name == "step_started":
            directions = event.get("joints", {})
            description = ", ".join(
                "{} {}".format(joint, direction)
                for joint, direction in directions.items()
            )
            print(
                "Step {}/{}: {}".format(
                    int(event.get("index", 0)) + 1,
                    event.get("total"),
                    description,
                ),
                flush=True,
            )
        elif event_name == "limit_recorded":
            print(
                "  limit motor {} ({}) = {:.4f} rad".format(
                    event.get("motor"), event.get("joint"), event.get("limit")
                ),
                flush=True,
            )
        elif event_name == "joint_calibrated":
            print(
                "  saved {} ratio {:.6f}".format(
                    event.get("joint"), event.get("ratio")
                ),
                flush=True,
            )
        elif event_name == "wrist_skipped":
            print("Wrist calibration skipped.", flush=True)
        elif event_name == "step_done":
            print("  step complete", flush=True)
        elif event_name == "calibration_aborted":
            print("Calibration aborted; releasing torque.", flush=True)
        elif event_name == "calibration_done":
            print("Calibration motion complete.", flush=True)

    try:
        print("Connected: {}".format(message), flush=True)
        print(
            "Keep the hand clear and watch for hard stops. "
            "Press Ctrl+C to abort.",
            flush=True,
        )
        if stop_requested:
            return 130
        hand.calibrate(
            blocking=True,
            force_wrist=not args.skip_wrist,
            progress_callback=progress,
        )
        if stop_requested:
            return 130
        if not hand.is_calibrated():
            raise RuntimeError("Calibration finished but the result is incomplete")
        completed = True
        print("Calibration saved to {}".format(hand.config.calibration_path), flush=True)
        print("Previous calibration backup: {}".format(backup_path), flush=True)
        return 0
    finally:
        try:
            hand.stop_task(timeout=5.0)
        except Exception:
            pass
        if not completed:
            shutil.copy2(backup_path, calibration_path)
            print(
                "Calibration did not complete; restored {}".format(backup_path),
                flush=True,
            )
        try:
            hand.disable_torque()
        except Exception as error:
            print("Torque release failed: {}".format(error), flush=True)
        try:
            hand.disconnect()
        except Exception as error:
            print("Disconnect failed: {}".format(error), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())

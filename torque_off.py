"""Connect to the ORCA hand, disable all motor torque, and disconnect."""

from __future__ import annotations

import argparse
import os

from orca_core import OrcaHand
from orca_core.hardware.feetech_client import FeetechClient


PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config",
        default=os.path.join(
            PROJECT_ROOT, "orca_core", "models", "v1", "orcahand-left", "config.yaml"
        ),
    )
    args = parser.parse_args()

    hand = OrcaHand(config_path=args.config)
    expected_ids = list(hand.config.motor_ids)
    found = FeetechClient.scan_for_motors(
        hand.config.port,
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
    try:
        failed_ids = hand.disable_torque()
        if failed_ids:
            raise RuntimeError("Torque disable not acknowledged by motor IDs {}".format(failed_ids))
    finally:
        hand.disconnect()
    print("All motors released.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Validate the Ubuntu PC product layout without moving the hand."""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

import yaml


PRODUCT_DIR = Path(__file__).resolve().parent
ROOT = PRODUCT_DIR.parent
sys.path.insert(0, str(ROOT))
CONFIG_PATH = ROOT / "orca_core" / "models" / "v1" / "orcahand-left" / "config.yaml"
CALIBRATION_PATH = CONFIG_PATH.with_name("calibration.yaml")


def check_file(path: Path, minimum_size: int = 1) -> tuple[bool, str]:
    if not path.is_file():
        return False, "missing"
    if path.stat().st_size < minimum_size:
        return False, "too small"
    return True, "ok"


def main() -> int:
    checks: list[dict[str, str | bool]] = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": ok, "detail": detail})

    add("python", sys.version_info >= (3, 10), sys.version.split()[0])
    add("architecture", os.uname().machine in ("x86_64", "amd64"), os.uname().machine)

    for module_name in ("numpy", "yaml", "cv2", "mediapipe", "serial"):
        try:
            module = importlib.import_module(module_name)
            version = getattr(module, "__version__", "loaded")
            add("module:" + module_name, True, str(version))
        except Exception as error:
            add("module:" + module_name, False, str(error))

    for relative_path, minimum_size in (
        (Path("install-pc.sh"), 1000),
        (Path("bootstrap-pc.sh"), 500),
        (Path("calibrate_hand.py"), 1000),
        (Path("calibrate_hand.sh"), 500),
        (Path("pi_hand_service.py"), 1000),
        (Path("hand_vision") / "hand_pose.py", 1000),
        (Path("hand_landmarker.task"), 1_000_000),
        (Path("gesture_follow.sh"), 100),
        (Path("lock_servos.sh"), 100),
        (CONFIG_PATH.relative_to(ROOT), 100),
        (CALIBRATION_PATH.relative_to(ROOT), 100),
        (Path("vision_calibration.yaml"), 100),
        (Path("thumb_closed_pose.yaml"), 100),
    ):
        ok, detail = check_file(ROOT / relative_path, minimum_size)
        add("file:" + str(relative_path), ok, detail)

    try:
        config = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}
        add("config:motor_type", config.get("motor_type") == "feetech", str(config.get("motor_type")))
        add("config:handedness", config.get("type") == "left", str(config.get("type")))
        motor_ids = config.get("motor_ids", [])
        add("config:motor_count", len(motor_ids) == 17, str(len(motor_ids)))
        add(
            "config:middle_mcp_motor",
            config.get("joint_to_motor_map", {}).get("middle_mcp") == -16,
            str(config.get("joint_to_motor_map", {}).get("middle_mcp")),
        )
        add("config:serial_port", config.get("port") == "auto", str(config.get("port")))
    except Exception as error:
        add("config:parse", False, str(error))

    try:
        calibration = yaml.safe_load(CALIBRATION_PATH.read_text(encoding="utf-8")) or {}
        limits = calibration.get("motor_limits", {})
        ratios = calibration.get("joint_to_motor_ratios", {})
        valid_limits = all(
            isinstance(limits.get(motor_id), list)
            and len(limits[motor_id]) == 2
            and all(value is not None for value in limits[motor_id])
            for motor_id in range(1, 18)
        )
        valid_ratios = all(float(ratios.get(motor_id, 0)) != 0 for motor_id in range(1, 18))
        add("calibration:flag", calibration.get("calibrated") is True, str(calibration.get("calibrated")))
        add("calibration:limits", valid_limits, "17 motors")
        add("calibration:ratios", valid_ratios, "17 motors")
    except Exception as error:
        add("calibration:parse", False, str(error))

    try:
        thumb_pose = yaml.safe_load((ROOT / "thumb_closed_pose.yaml").read_text(encoding="utf-8")) or {}
        joints = thumb_pose.get("joints", {})
        add(
            "thumb_pose:joints",
            all(name in joints for name in ("thumb_mcp", "thumb_abd", "thumb_pip", "thumb_dip")),
            str(sorted(joints)),
        )
    except Exception as error:
        add("thumb_pose:parse", False, str(error))

    try:
        from orca_core.hardware.feetech_client import FeetechClient

        add("orca:feetech_import", True, "loaded")
        add(
            "orca:single_turn_safety",
            FeetechClient.supports_wrap_offsets is False,
            str(FeetechClient.supports_wrap_offsets),
        )
    except Exception as error:
        add("orca:feetech_import", False, str(error))

    print(json.dumps({"root": str(ROOT), "checks": checks}, ensure_ascii=False, indent=2))
    return 0 if all(item["ok"] for item in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())

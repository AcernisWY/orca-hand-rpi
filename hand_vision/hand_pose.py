"""Convert MediaPipe hand landmarks into conservative ORCA joint targets."""

from __future__ import annotations

import math
import os
import statistics
from typing import Dict, Mapping, MutableMapping, Sequence, Tuple

import yaml


JOINT_IDS = (
    "thumb_mcp", "thumb_abd", "thumb_pip", "thumb_dip",
    "index_abd", "index_mcp", "index_pip",
    "middle_abd", "middle_mcp", "middle_pip",
    "ring_abd", "ring_mcp", "ring_pip",
    "pinky_abd", "pinky_mcp", "pinky_pip", "wrist",
)
THUMB_JOINTS = ("thumb_mcp", "thumb_abd", "thumb_pip", "thumb_dip")

NEUTRAL_POSITION = {
    "thumb_mcp": 1.573, "thumb_abd": 13.983, "thumb_pip": 25.297, "thumb_dip": -3.8,
    "index_abd": 16.792, "index_mcp": 5.575, "index_pip": 43.485,
    "middle_abd": 1.981, "middle_mcp": 28.331, "middle_pip": 37.104,
    "ring_abd": -12.164, "ring_mcp": 16.628, "ring_pip": 32.033,
    "pinky_abd": -12.026, "pinky_mcp": 54.196, "pinky_pip": 21.568,
    "wrist": -0.185,
}

JOINT_ROMS = {
    "thumb_mcp": (-50.0, 50.0), "thumb_abd": (-20.0, 42.0),
    "thumb_pip": (-12.0, 108.0), "thumb_dip": (-20.0, 112.0),
    "index_abd": (-37.0, 37.0), "index_mcp": (-20.0, 95.0), "index_pip": (-20.0, 108.0),
    "middle_abd": (-37.0, 37.0), "middle_mcp": (-20.0, 91.0), "middle_pip": (-20.0, 107.0),
    "ring_abd": (-37.0, 37.0), "ring_mcp": (-20.0, 91.0), "ring_pip": (-20.0, 107.0),
    "pinky_abd": (-37.0, 37.0), "pinky_mcp": (-20.0, 98.0), "pinky_pip": (-20.0, 108.0),
    "wrist": (-50.0, 30.0),
}

FINGER_POINTS = {
    "index": (5, 6, 7, 8),
    "middle": (9, 10, 11, 12),
    "ring": (13, 14, 15, 16),
    "pinky": (17, 18, 19, 20),
}

FINGER_ANGLE_CALIBRATION = {
    "index": {
        "mcp": (139.4, 108.2),
        "pip": (175.1, 98.0),
    },
    "middle": {
        "mcp": (165.2, 103.8),
        "pip": (149.1, 99.2),
    },
    "ring": {
        "mcp": (153.1, 91.3),
        "pip": (161.5, 99.7),
    },
    "pinky": {
        "mcp": (168.0, 101.0),
        "pip": (164.0, 117.4),
    },
}

THUMB_ABD_CALIBRATION = (1.33, 0.59)
THUMB_ABD_OPEN_TARGET = NEUTRAL_POSITION["thumb_abd"]
THUMB_ABD_CLOSED_TARGET = JOINT_ROMS["thumb_abd"][1]
THUMB_ABD_OUTWARD_OFFSET = 18.0
THUMB_CUSTOM_POSE_BLEND_START = 0.65

FINGER_PIP_OCCLUSION_THRESHOLD = 0.62
FINGER_PIP_OCCLUSION_TARGET = 0.90
FINGER_MCP_OCCLUSION_THRESHOLD = 0.72
FINGER_MCP_OCCLUSION_TARGET = 0.84
FIST_CLOSURE_THRESHOLD = 0.72
FIST_MCP_OCCLUSION_TARGET = 0.90
THUMB_FIST_CLOSURE_THRESHOLD = 0.75
THUMB_FIST_CLOSED_TARGET = 0.78
THUMB_GESTURE_MCP_TARGET = 0.90
THUMB_GESTURE_ABD_TARGET = 0.90
OPEN_FINGER_PIP_THRESHOLD = 0.20
OPEN_FINGER_DIP_ANGLE = 140.0
OPEN_HAND_FINGER_COUNT = 3
OPEN_HAND_MCP_LIMIT = 0.15


def _default_vision_calibration() -> Dict[str, object]:
    return {
        "finger_angles": {
            finger: {joint: tuple(values) for joint, values in joints.items()}
            for finger, joints in FINGER_ANGLE_CALIBRATION.items()
        },
        "thumb_angles": {
            "mcp": (175.0, 55.0),
            "ip": (175.0, 55.0),
        },
        "thumb_abduction": tuple(THUMB_ABD_CALIBRATION),
    }


def load_vision_calibration(path: str) -> Dict[str, object]:
    calibration = _default_vision_calibration()
    if not path or not os.path.exists(path):
        return calibration

    with open(path, "r", encoding="utf-8") as stream:
        data = yaml.safe_load(stream) or {}
    raw_fingers = data.get("finger_angles", {})
    for finger, joints in calibration["finger_angles"].items():
        for joint, default_values in joints.items():
            raw_values = raw_fingers.get(finger, {}).get(joint, {})
            open_angle = float(raw_values.get("open", default_values[0]))
            closed_angle = float(raw_values.get("closed", default_values[1]))
            if open_angle <= closed_angle + 1.0:
                raise ValueError(
                    "Invalid vision calibration for {} {}: open must exceed closed.".format(
                        finger, joint
                    )
                )
            calibration["finger_angles"][finger][joint] = (open_angle, closed_angle)

    raw_thumb_angles = data.get("thumb_angles", {})
    for joint, default_values in calibration["thumb_angles"].items():
        raw_values = raw_thumb_angles.get(joint, {})
        open_angle = float(raw_values.get("open", default_values[0]))
        closed_angle = float(raw_values.get("closed", default_values[1]))
        if open_angle <= closed_angle + 1.0:
            raise ValueError(
                "Invalid vision calibration for thumb {}: open must exceed closed.".format(
                    joint
                )
            )
        calibration["thumb_angles"][joint] = (open_angle, closed_angle)

    raw_thumb = data.get("thumb_abduction", {})
    thumb_open = float(raw_thumb.get("open_ratio", calibration["thumb_abduction"][0]))
    thumb_closed = float(raw_thumb.get("closed_ratio", calibration["thumb_abduction"][1]))
    if thumb_open <= thumb_closed + 0.01:
        raise ValueError("Invalid vision calibration for thumb abduction.")
    calibration["thumb_abduction"] = (thumb_open, thumb_closed)
    return calibration


def load_thumb_closed_pose(path: str) -> Dict[str, float] | None:
    if not path or not os.path.exists(path):
        return None

    with open(path, "r", encoding="utf-8") as stream:
        data = yaml.safe_load(stream) or {}
    raw_joints = data.get("joints", data)
    pose = {}
    for joint in THUMB_JOINTS:
        if joint not in raw_joints:
            raise ValueError("Custom thumb pose is missing {}.".format(joint))
        value = float(raw_joints[joint])
        if not math.isfinite(value):
            raise ValueError("Custom thumb pose has a non-finite {} value.".format(joint))
        lower, upper = JOINT_ROMS[joint]
        if value < lower or value > upper:
            raise ValueError(
                "Custom thumb pose {}={:.2f} is outside [{:.2f}, {:.2f}].".format(
                    joint, value, lower, upper
                )
            )
        pose[joint] = value
    return pose


def save_vision_calibration(path: str, calibration: Mapping[str, object]) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    finger_angles = calibration["finger_angles"]
    data = {
        "version": 1,
        "finger_angles": {
            finger: {
                joint: {"open": round(values[0], 3), "closed": round(values[1], 3)}
                for joint, values in joints.items()
            }
            for finger, joints in finger_angles.items()
        },
        "thumb_angles": {
            joint: {"open": round(values[0], 3), "closed": round(values[1], 3)}
            for joint, values in calibration["thumb_angles"].items()
        },
        "thumb_abduction": {
            "open_ratio": round(calibration["thumb_abduction"][0], 5),
            "closed_ratio": round(calibration["thumb_abduction"][1], 5),
        },
    }
    temporary_path = path + ".tmp"
    with open(temporary_path, "w", encoding="utf-8") as stream:
        yaml.safe_dump(data, stream, sort_keys=False)
    os.replace(temporary_path, path)


def _point(landmarks: Sequence[object], index: int) -> Tuple[float, float, float]:
    point = landmarks[index]
    if isinstance(point, Mapping):
        return float(point["x"]), float(point["y"]), float(point.get("z", 0.0))
    if hasattr(point, "x"):
        return float(point.x), float(point.y), float(point.z)
    return float(point[0]), float(point[1]), float(point[2])


def joint_angle_degrees(first, middle, last) -> float:
    """Return the inner angle at *middle* in degrees."""
    first_vector = (first[0] - middle[0], first[1] - middle[1], first[2] - middle[2])
    last_vector = (last[0] - middle[0], last[1] - middle[1], last[2] - middle[2])
    first_length = math.sqrt(sum(value * value for value in first_vector))
    last_length = math.sqrt(sum(value * value for value in last_vector))
    if first_length < 1e-8 or last_length < 1e-8:
        return 180.0
    cosine = sum(a * b for a, b in zip(first_vector, last_vector)) / (first_length * last_length)
    return math.degrees(math.acos(max(-1.0, min(1.0, cosine))))


def _flexion_fraction(angle: float, open_angle: float = 175.0, closed_angle: float = 55.0) -> float:
    return max(0.0, min(1.0, (open_angle - angle) / (open_angle - closed_angle)))


def _finger_flexion_fraction(finger: str, joint: str, angle: float) -> float:
    open_angle, closed_angle = FINGER_ANGLE_CALIBRATION[finger][joint]
    return _flexion_fraction(angle, open_angle, closed_angle)


def _rom_value(joint: str, fraction: float) -> float:
    lower, upper = JOINT_ROMS[joint]
    return lower + max(0.0, min(1.0, fraction)) * (upper - lower)


def _palm_center(points: Sequence[Tuple[float, float, float]]) -> Tuple[float, float, float]:
    palm_points = [points[index] for index in (0, 5, 9, 13, 17)]
    return tuple(sum(point[axis] for point in palm_points) / len(palm_points) for axis in range(3))


def _finger_flexion_fractions(
    points: Sequence[Tuple[float, float, float]],
    palm_center: Tuple[float, float, float],
    finger: str,
    mcp: int,
    pip: int,
    dip: int,
) -> Tuple[float, float]:
    mcp_fraction = _finger_flexion_fraction(
        finger,
        "mcp",
        joint_angle_degrees(palm_center, points[mcp], points[pip]),
    )
    pip_fraction = _finger_flexion_fraction(
        finger,
        "pip",
        joint_angle_degrees(points[mcp], points[pip], points[dip]),
    )
    return mcp_fraction, pip_fraction


def landmarks_to_measurements(landmarks: Sequence[object]) -> Dict[str, object]:
    if len(landmarks) != 21:
        raise ValueError("Expected exactly 21 hand landmarks.")

    points = [_point(landmarks, index) for index in range(21)]
    palm_center = _palm_center(points)
    finger_angles = {}
    for finger, (mcp, pip, _dip, _tip) in FINGER_POINTS.items():
        mcp_reference = points[0] if finger == "pinky" else palm_center
        finger_angles[finger] = {
            "mcp": joint_angle_degrees(mcp_reference, points[mcp], points[pip]),
            "pip": joint_angle_degrees(points[mcp], points[pip], points[_dip]),
        }
    thumb_mcp_angle = joint_angle_degrees(points[1], points[2], points[3])
    thumb_ip_angle = joint_angle_degrees(points[2], points[3], points[4])
    palm_width = max(math.dist(points[5], points[17]), 1e-6)
    return {
        "fingers": finger_angles,
        "thumb": {
            "mcp": thumb_mcp_angle,
            "ip": thumb_ip_angle,
            "abd_ratio": math.dist(points[4], palm_center) / palm_width,
        },
    }


def fit_vision_calibration(
    open_samples: Sequence[Mapping[str, object]],
    closed_samples: Sequence[Mapping[str, object]],
) -> Dict[str, object]:
    if len(open_samples) < 10 or len(closed_samples) < 10:
        raise ValueError("At least 10 valid samples are required for each pose.")

    finger_angles = {}
    for finger in FINGER_POINTS:
        finger_angles[finger] = {}
        for joint in ("mcp", "pip"):
            open_values = [sample["fingers"][finger][joint] for sample in open_samples]
            closed_values = [sample["fingers"][finger][joint] for sample in closed_samples]
            open_angle = statistics.median(open_values)
            closed_angle = statistics.median(closed_values)
            if open_angle <= closed_angle + 5.0:
                raise ValueError(
                    "{} {} did not separate enough: open {:.1f}, closed {:.1f}.".format(
                        finger, joint, open_angle, closed_angle
                    )
                )
            finger_angles[finger][joint] = (open_angle, closed_angle)

    open_thumb_ratio = statistics.median(
        sample["thumb"]["abd_ratio"] for sample in open_samples
    )
    closed_thumb_ratio = statistics.median(
        sample["thumb"]["abd_ratio"] for sample in closed_samples
    )
    if open_thumb_ratio <= closed_thumb_ratio + 0.05:
        raise ValueError(
            "Thumb abduction did not separate enough: open {:.2f}, closed {:.2f}.".format(
                open_thumb_ratio, closed_thumb_ratio
            )
        )
    thumb_angles = {}
    for joint in ("mcp", "ip"):
        open_angle = statistics.median(sample["thumb"][joint] for sample in open_samples)
        closed_angle = statistics.median(sample["thumb"][joint] for sample in closed_samples)
        if open_angle <= closed_angle + 5.0:
            raise ValueError(
                "thumb {} did not separate enough: open {:.1f}, closed {:.1f}.".format(
                    joint, open_angle, closed_angle
                )
            )
        thumb_angles[joint] = (open_angle, closed_angle)
    return {
        "finger_angles": finger_angles,
        "thumb_angles": thumb_angles,
        "thumb_abduction": (open_thumb_ratio, closed_thumb_ratio),
    }


def _apply_occlusion_compensation(
    finger_fractions: MutableMapping[str, MutableMapping[str, float]],
    finger_angles: Mapping[str, Mapping[str, float]],
    thumb_fractions: MutableMapping[str, float],
    diagnostics: MutableMapping[str, object] | None = None,
) -> Tuple[bool, bool]:
    """Recover likely flexion when front-view landmarks are self-occluded."""
    raw_finger_fractions = {
        finger: dict(values) for finger, values in finger_fractions.items()
    }
    finger_curl = {
        finger: max(values["mcp"], values["pip"])
        for finger, values in raw_finger_fractions.items()
    }
    closed_fingers = sum(
        value >= FIST_CLOSURE_THRESHOLD for value in finger_curl.values()
    )
    extended_fingers = sum(
        values["pip"] <= OPEN_FINGER_PIP_THRESHOLD
        and finger_angles[finger]["dip"] >= OPEN_FINGER_DIP_ANGLE
        for finger, values in raw_finger_fractions.items()
    )
    open_like = extended_fingers >= OPEN_HAND_FINGER_COUNT
    fist_like = closed_fingers >= 3 and (
        sum(finger_curl.values()) / max(1, len(finger_curl)) >= FIST_CLOSURE_THRESHOLD
    )
    adjustments = {}
    for finger, values in finger_fractions.items():
        raw_mcp = values["mcp"]
        raw_pip = values["pip"]
        compensated_mcp = raw_mcp
        compensated_pip = raw_pip
        if (
            open_like
            and raw_pip <= OPEN_FINGER_PIP_THRESHOLD
            and finger_angles[finger]["dip"] >= OPEN_FINGER_DIP_ANGLE
        ):
            compensated_mcp = min(compensated_mcp, OPEN_HAND_MCP_LIMIT)
        if raw_pip >= FINGER_PIP_OCCLUSION_THRESHOLD and raw_mcp >= 0.90:
            compensated_pip = max(raw_pip, FINGER_PIP_OCCLUSION_TARGET)
        if fist_like and raw_pip >= FINGER_PIP_OCCLUSION_THRESHOLD:
            compensated_mcp = max(raw_mcp, FIST_MCP_OCCLUSION_TARGET)
        elif raw_pip >= FINGER_PIP_OCCLUSION_THRESHOLD and raw_mcp < FINGER_MCP_OCCLUSION_THRESHOLD:
            mcp_target = FINGER_MCP_OCCLUSION_TARGET
            compensated_mcp = max(raw_mcp, mcp_target)
        values["mcp"] = max(0.0, min(1.0, compensated_mcp))
        values["pip"] = max(0.0, min(1.0, compensated_pip))
        if values["mcp"] != raw_mcp or values["pip"] != raw_pip:
            adjustments[finger] = {
                "raw_mcp_fraction": round(raw_mcp, 4),
                "raw_pip_fraction": round(raw_pip, 4),
                "mcp_fraction": round(values["mcp"], 4),
                "pip_fraction": round(values["pip"], 4),
            }

    raw_thumb_fractions = dict(thumb_fractions)
    thumb_closed = max(thumb_fractions["mcp"], thumb_fractions["abd"]) >= THUMB_FIST_CLOSURE_THRESHOLD
    thumb_gesture_closed = thumb_closed and closed_fingers >= 2
    if thumb_gesture_closed:
        thumb_fractions["mcp"] = max(thumb_fractions["mcp"], THUMB_GESTURE_MCP_TARGET)
        thumb_fractions["abd"] = max(thumb_fractions["abd"], THUMB_GESTURE_ABD_TARGET)
        thumb_fractions["ip"] = max(thumb_fractions["ip"], THUMB_FIST_CLOSED_TARGET)
    thumb_adjustments = {
        joint: {
            "raw_fraction": round(raw_thumb_fractions[joint], 4),
            "fraction": round(thumb_fractions[joint], 4),
        }
        for joint in ("mcp", "ip", "abd")
        if thumb_fractions[joint] != raw_thumb_fractions[joint]
    }

    if diagnostics is not None:
        diagnostics["occlusion_compensation"] = {
            "fist_like": fist_like,
            "open_like": open_like,
            "closed_fingers": closed_fingers,
            "extended_fingers": extended_fingers,
            "thumb_closed": thumb_closed,
            "thumb_gesture_closed": thumb_gesture_closed,
            "finger_adjustments": adjustments,
            "thumb_adjustments": thumb_adjustments,
            "thumb_ip_adjusted": "ip" in thumb_adjustments,
            "raw_thumb_ip_fraction": round(raw_thumb_fractions["ip"], 4),
            "thumb_ip_fraction": round(thumb_fractions["ip"], 4),
        }
    return thumb_closed, thumb_gesture_closed


def landmarks_to_joint_targets(
    landmarks: Sequence[object],
    include_abduction: bool = False,
    diagnostics: MutableMapping[str, object] | None = None,
    vision_calibration: Mapping[str, object] | None = None,
    thumb_closed_pose: Mapping[str, float] | None = None,
) -> Dict[str, float]:
    """Map one 21-point hand to ORCA degrees.

    MCP flexion uses a palm-center reference. MCP and PIP are mapped
    independently so one partially occluded landmark does not force the whole
    finger to the same angle. Fully extended landmarks use the ROM lower limit;
    flexion moves toward the configured ROM upper limit.
    """
    if len(landmarks) != 21:
        raise ValueError("Expected exactly 21 hand landmarks.")

    points = [_point(landmarks, index) for index in range(21)]
    calibration = vision_calibration or _default_vision_calibration()
    finger_angle_calibration = calibration["finger_angles"]
    targets = dict(NEUTRAL_POSITION)
    palm_center = _palm_center(points)
    finger_fractions = {}
    finger_angles = {}
    for finger, (mcp, pip, dip, tip) in FINGER_POINTS.items():
        mcp_reference = points[0] if finger == "pinky" else palm_center
        mcp_angle = joint_angle_degrees(mcp_reference, points[mcp], points[pip])
        pip_angle = joint_angle_degrees(points[mcp], points[pip], points[dip])
        dip_angle = joint_angle_degrees(points[pip], points[dip], points[tip])
        mcp_fraction = _flexion_fraction(
            mcp_angle,
            finger_angle_calibration[finger]["mcp"][0],
            finger_angle_calibration[finger]["mcp"][1],
        )
        pip_fraction = _flexion_fraction(
            pip_angle,
            finger_angle_calibration[finger]["pip"][0],
            finger_angle_calibration[finger]["pip"][1],
        )
        finger_fractions[finger] = {"mcp": mcp_fraction, "pip": pip_fraction}
        finger_angles[finger] = {
            "mcp": mcp_angle,
            "pip": pip_angle,
            "dip": dip_angle,
        }

    thumb_mcp_angle = joint_angle_degrees(points[1], points[2], points[3])
    thumb_ip_angle = joint_angle_degrees(points[2], points[3], points[4])
    palm_width = max(math.dist(points[5], points[17]), 1e-6)
    thumb_tip_palm_ratio = math.dist(points[4], palm_center) / palm_width
    thumb_fractions = {
        "mcp": _flexion_fraction(
            thumb_mcp_angle,
            calibration["thumb_angles"]["mcp"][0],
            calibration["thumb_angles"]["mcp"][1],
        ),
        "ip": _flexion_fraction(
            thumb_ip_angle,
            calibration["thumb_angles"]["ip"][0],
            calibration["thumb_angles"]["ip"][1],
        ),
        "abd": _flexion_fraction(
            thumb_tip_palm_ratio,
            calibration["thumb_abduction"][0],
            calibration["thumb_abduction"][1],
        ),
    }
    _thumb_closed, thumb_gesture_closed = _apply_occlusion_compensation(
        finger_fractions,
        finger_angles,
        thumb_fractions,
        diagnostics,
    )

    finger_diagnostics = {}
    for finger, (mcp, pip, dip, tip) in FINGER_POINTS.items():
        mcp_angle = finger_angles[finger]["mcp"]
        pip_angle = finger_angles[finger]["pip"]
        dip_angle = finger_angles[finger]["dip"]
        mcp_fraction = finger_fractions[finger]["mcp"]
        pip_fraction = finger_fractions[finger]["pip"]
        mcp_target = _rom_value(f"{finger}_mcp", mcp_fraction)
        pip_target = _rom_value(f"{finger}_pip", pip_fraction)
        targets[f"{finger}_mcp"] = mcp_target
        targets[f"{finger}_pip"] = pip_target
        finger_diagnostics[finger] = {
            "mcp_angle_deg": round(mcp_angle, 2),
            "pip_angle_deg": round(pip_angle, 2),
            "dip_angle_deg": round(dip_angle, 2),
            "mcp_fraction": round(mcp_fraction, 4),
            "pip_fraction": round(pip_fraction, 4),
            "mcp_target_deg": round(mcp_target, 2),
            "pip_target_deg": round(pip_target, 2),
        }

    thumb_mcp_fraction = thumb_fractions["mcp"]
    thumb_ip_fraction = thumb_fractions["ip"]
    thumb_mcp_target = _rom_value("thumb_mcp", thumb_mcp_fraction)
    thumb_pip_target = _rom_value("thumb_pip", thumb_ip_fraction)
    thumb_dip_target = _rom_value("thumb_dip", thumb_ip_fraction)
    thumb_abd_fraction = thumb_fractions["abd"]
    thumb_abd_target = (
        THUMB_ABD_OPEN_TARGET
        + thumb_abd_fraction * (THUMB_ABD_CLOSED_TARGET - THUMB_ABD_OPEN_TARGET)
        - THUMB_ABD_OUTWARD_OFFSET
    )
    targets["thumb_mcp"] = thumb_mcp_target
    targets["thumb_abd"] = thumb_abd_target
    targets["thumb_pip"] = thumb_pip_target
    targets["thumb_dip"] = thumb_dip_target

    custom_pose_weight = 0.0
    if thumb_closed_pose:
        thumb_closure = max(thumb_mcp_fraction, thumb_ip_fraction, thumb_abd_fraction)
        custom_pose_weight = max(
            0.0,
            min(
                1.0,
                (thumb_closure - THUMB_CUSTOM_POSE_BLEND_START)
                / (1.0 - THUMB_CUSTOM_POSE_BLEND_START),
            ),
        )
        if thumb_gesture_closed:
            custom_pose_weight = 1.0
        for joint in THUMB_JOINTS:
            default_target = targets[joint]
            custom_target = float(thumb_closed_pose[joint])
            targets[joint] = (
                default_target * (1.0 - custom_pose_weight)
                + custom_target * custom_pose_weight
            )

    if diagnostics is not None:
        diagnostics["thumb"] = {
            "mcp_angle_deg": round(thumb_mcp_angle, 2),
            "ip_angle_deg": round(thumb_ip_angle, 2),
            "tip_palm_ratio": round(thumb_tip_palm_ratio, 4),
            "mcp_fraction": round(thumb_mcp_fraction, 4),
            "ip_fraction": round(thumb_ip_fraction, 4),
            "abd_fraction": round(thumb_abd_fraction, 4),
            "mcp_target_deg": round(thumb_mcp_target, 2),
            "pip_target_deg": round(thumb_pip_target, 2),
            "dip_target_deg": round(thumb_dip_target, 2),
            "abd_target_deg": round(thumb_abd_target, 2),
            "custom_pose_weight": round(custom_pose_weight, 4),
            "custom_pose_active": bool(thumb_closed_pose),
        }

    if include_abduction:
        targets.update(_estimate_abduction(points))
    targets = {
        joint: max(JOINT_ROMS[joint][0], min(JOINT_ROMS[joint][1], value))
        for joint, value in targets.items()
    }
    if diagnostics is not None:
        diagnostics["fingers"] = finger_diagnostics
        diagnostics["targets"] = {
            joint: round(value, 2) for joint, value in targets.items()
        }
    return targets


def _estimate_abduction(points: Sequence[Tuple[float, float, float]]) -> Dict[str, float]:
    palm_width = math.dist(points[5], points[17])
    if palm_width < 1e-6:
        return {joint: NEUTRAL_POSITION[joint] for joint in ("thumb_abd", "index_abd", "middle_abd", "ring_abd", "pinky_abd")}
    finger_x = [points[index][0] for index in (5, 9, 13, 17)]
    center_x = sum(finger_x) / len(finger_x)
    spread = max(-1.0, min(1.0, (finger_x[0] - center_x) / palm_width * 3.0))
    return {
        "thumb_abd": NEUTRAL_POSITION["thumb_abd"],
        "index_abd": max(-37.0, min(37.0, NEUTRAL_POSITION["index_abd"] + spread * 12.0)),
        "middle_abd": NEUTRAL_POSITION["middle_abd"],
        "ring_abd": NEUTRAL_POSITION["ring_abd"],
        "pinky_abd": max(-37.0, min(37.0, NEUTRAL_POSITION["pinky_abd"] - spread * 12.0)),
    }


class ExponentialSmoother:
    def __init__(self, alpha: float = 0.25):
        self.alpha = max(0.01, min(1.0, float(alpha)))
        self.value = None

    def update(self, target: Mapping[str, float]) -> Dict[str, float]:
        if self.value is None:
            self.value = dict(target)
        else:
            self.value = {
                joint: self.value.get(joint, target[joint]) * (1.0 - self.alpha) + target[joint] * self.alpha
                for joint in target
            }
        return dict(self.value)

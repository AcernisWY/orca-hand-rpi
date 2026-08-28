"""Read motor 16 state without commanding motion."""

import json
import os

from orca_core import OrcaHand


PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(
    PROJECT_ROOT, "orca_core", "models", "v1", "orcahand-left", "config.yaml"
)
MOTOR_ID = 16
JOINT = "middle_mcp"


def main():
    hand = OrcaHand(config_path=CONFIG_PATH)
    connected = False
    try:
        success, message = hand.connect(interactive=False)
        if not success:
            raise RuntimeError(message)
        connected = True

        failed_ids = hand.disable_torque()
        if failed_ids:
            raise RuntimeError(
                "Torque disable not acknowledged by motor IDs {}".format(
                    failed_ids
                )
            )

        hand._compute_wrap_offsets_dict()
        with hand._motor_lock:
            state = hand.motor_client.read_position_velocity_current()
            read_ok = hand.motor_client.last_read_ok
        if not read_ok:
            raise RuntimeError("Motor state read did not return fresh data")

        motor_index = hand.config.motor_id_to_idx_dict[MOTOR_ID]
        joint_positions = hand._motor_to_joint_pos(state.position)
        print(
            json.dumps(
                {
                    "motor_id": MOTOR_ID,
                    "joint": JOINT,
                    "raw_position_rad": float(state.position[motor_index]),
                    "joint_position_deg": float(joint_positions[JOINT]),
                    "wrap_offset_rad": float(hand._wrap_offsets_dict[MOTOR_ID]),
                    "all_wrap_offsets_zero": all(
                        value == 0.0
                        for value in hand._wrap_offsets_dict.values()
                    ),
                    "torque_disabled": True,
                },
                ensure_ascii=False,
            )
        )
    finally:
        if connected:
            hand.disable_torque()
            hand.disconnect()


if __name__ == "__main__":
    main()

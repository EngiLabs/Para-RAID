from __future__ import annotations

from prompt_toolkit.completion import NestedCompleter


def create_cli_completer() -> NestedCompleter:
    return NestedCompleter.from_nested_dict({
        "twist": None,
        "goto_delta": None,
        "stop": None,
        "estop": None,
        "speed": {"20": None, "40": None, "60": None, "80": None, "100": None, "120": None},
        "gait": {
            "push": None,
            "trot": None,
            "creep": None,
        },
        "body_pose": None,
        "leg_vectors": None,
        "pose": None,
        "home": None,
        "relax": None,
        "wake": None,
        "reset_odom": None,
        "goto": None,
        "say": None,
        "photo": None,
        "video": None,
        "status": None,
        "telemetry": None,
        "help": None,
        "exit": None,
        "quit": None,
    })

from __future__ import annotations

import re
from typing import Any

from config import DEFAULT_SPEED_MMS, MAX_LINEAR_SPEED_MMS


def parse_duration(token: str) -> float:
    token = token.strip().lower()
    if not token:
        raise ValueError("empty duration")

    m_ms = re.fullmatch(r"(\d+(?:\.\d+)?)\s*ms", token)
    if m_ms:
        return float(m_ms.group(1)) / 1000.0

    m_s = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(?:s|sec)?", token)
    if m_s:
        return float(m_s.group(1))

    raise ValueError(f"invalid duration format: '{token}' (expected e.g. 2, 2s, 500ms)")


def parse_command(raw_input: str, current_speed_mms: float = DEFAULT_SPEED_MMS) -> dict[str, Any] | None:
    raw = raw_input.strip()
    if not raw:
        return None

    tokens = raw.split()
    cmd = tokens[0].lower()
    args = tokens[1:]

    if cmd in ("twist", "set_twist"):
        if len(args) < 2 or len(args) > 4:
            raise ValueError("usage: twist <vx_mms> <vz_mms> [omega_mrad_s] [duration_s|ms]")
        vx = float(args[0])
        vz = float(args[1])
        omega = float(args[2]) if len(args) >= 3 else 0.0
        dur = parse_duration(args[3]) if len(args) >= 4 else None
        return {
            "action": "twist",
            "vx_mms": vx,
            "vz_mms": vz,
            "omega_mrad_s": omega,
            "duration_s": dur,
        }

    if cmd == "goto_delta":
        if len(args) < 2 or len(args) > 4:
            raise ValueError("usage: goto_delta <dx_mm> <dz_mm> [dpsi_mrad] [max_v_mms]")
        res: dict[str, Any] = {
            "action": "goto_delta",
            "dx_mm": float(args[0]),
            "dz_mm": float(args[1]),
            "dpsi_mrad": float(args[2]) if len(args) >= 3 else 0.0,
        }
        if len(args) >= 4:
            res["max_v_mms"] = float(args[3])
        return res

    if cmd in ("stop", "halt", "x"):
        return {"action": "stop", "immediate": False}

    if cmd == "estop":
        return {"action": "estop", "immediate": True}

    if cmd in ("speed", "set_speed"):
        if not args:
            raise ValueError(f"usage: speed <1..{int(MAX_LINEAR_SPEED_MMS)}> (mm/s)")
        val = round(max(1.0, min(MAX_LINEAR_SPEED_MMS, float(args[0]))), 1)
        return {"action": "set_speed", "speed_mms": val}

    if cmd in ("gait", "set_gait"):
        if not args:
            raise ValueError("usage: gait <push|trot|creep>")
        gait_name = args[0].lower()
        if gait_name not in ("push", "trot", "creep"):
            raise ValueError(f"unknown gait: '{gait_name}' (allowed: push, trot, creep)")
        return {"action": "set_gait", "gait": gait_name}

    if cmd in ("body_pose", "set_body_pose"):
        if len(args) != 6:
            raise ValueError("usage: body_pose <dx_mm> <dy_mm> <dz_mm> <roll_rad> <pitch_rad> <yaw_rad>")
        return {
            "action": "set_body_pose",
            "dx": float(args[0]),
            "dy": float(args[1]),
            "dz": float(args[2]),
            "roll": float(args[3]),
            "pitch": float(args[4]),
            "yaw": float(args[5]),
        }

    if cmd in ("leg_vectors", "set_leg_vectors"):
        if len(args) != 14:
            raise ValueError(
                "usage: leg_vectors <leg_mask(0..15)> <mode(0=pos_mm|1=vel_mms)> "
                "<RF:x y z> <LF:x y z> <RB:x y z> <LB:x y z>"
            )
        leg_mask = int(args[0], 0) & 0x0F
        mode = int(args[1])
        if mode not in (0, 1):
            raise ValueError("mode must be 0 (position offset mm) or 1 (velocity vector mm/s)")
        nums = [float(v) for v in args[2:]]
        vectors = [nums[i:i + 3] for i in range(0, 12, 3)]
        return {
            "action": "set_leg_vectors",
            "leg_mask": leg_mask,
            "mode": mode,
            "vectors": vectors,
        }

    if cmd in ("pose", "set_pose"):
        if len(args) == 1:
            from core.emotes import POSE_PRESETS

            preset_key = args[0].lower()
            if preset_key in POSE_PRESETS:
                return {"action": "set_pose", "angles": list(POSE_PRESETS[preset_key])}
            raise ValueError(f"unknown pose preset '{args[0]}'; available: {', '.join(POSE_PRESETS)}")
        if len(args) != 12:
            raise ValueError("usage: pose <preset|12 angles in deg: RF, LF, RB, LB × (phi, alpha, beta)>")
        return {"action": "set_pose", "angles": [float(a) for a in args]}

    if cmd in ("emote", "эмоут"):
        if not args:
            raise ValueError("usage: emote <hi|wave|fortnite|star>")
        return {"action": "emote", "emote": " ".join(args)}

    if cmd == "home":
        return {"action": "home"}

    if cmd == "relax":
        return {"action": "relax"}

    if cmd == "wake":
        return {"action": "wake"}

    if cmd == "reset_odom":
        return {"action": "reset_odom"}

    if cmd in ("goto", "navigate", "nav"):
        if len(args) < 2:
            raise ValueError("wtf ya doing bro")
        return {"action": "goto", "x": float(args[0]), "y": float(args[1])}

    if cmd in ("say", "nlu", "text"):
        if not args:
            raise ValueError("usage: say <something>")
        return {"action": "text", "text": " ".join(args)}

    if cmd in ("photo", "shot", "capture"):
        return {"action": "photo", "save_path": args[0] if args else None}

    if cmd in ("video", "start_video"):
        return {"action": "start_video"}

    if cmd in ("status", "telemetry", "stat"):
        return {"action": "status"}

    if cmd in ("help", "?"):
        return {"action": "help"}

    if cmd in ("exit", "quit", "q"):
        return {"action": "exit"}

    raise ValueError(f"unknown cmd: '{cmd}'\nskill issue, i guess")  # он сам это написал

from pydantic import BaseModel
from fastapi import APIRouter, HTTPException
from config import MAX_LINEAR_SPEED_MMS
from core import raid, state_snapshot
from typing import Any


class CommandRequest(BaseModel):
    action: str
    direction: str | None = None
    distance_m: float | None = None
    duration_s: float | None = None
    speed_mms: float | None = None
    gait: str | None = None
    state: int | bool | None = None
    angles: list[float] | None = None
    x: float | None = None
    y: float | None = None
    vx_mms: float | None = None
    vz_mms: float | None = None
    omega_mrad_s: float | None = None
    dx_mm: float | None = None
    dz_mm: float | None = None
    dpsi_mrad: float | None = None
    max_v_mms: float | None = None
    dx: float | None = None
    dy: float | None = None
    dz: float | None = None
    roll: float | None = None
    pitch: float | None = None
    yaw: float | None = None
    leg_mask: int | None = None
    mode: int | None = None
    vectors: list[list[float]] | None = None
    immediate: bool | None = None
    emote: str | None = None


router = APIRouter()

MOVE_ACTIONS = (
    "forward",
    "backward",
    "left",
    "right",
    "turn_left",
    "turn_right",
    "strafe_left",
    "strafe_right",
    "move",
)


@router.post("/command")
async def post_command(cmd: CommandRequest) -> dict[str, Any]:
    action = cmd.action.lower()

    if action in ("twist", "set_twist"):
        return await raid.set_twist(
            vx_mms=cmd.vx_mms or 0.0,
            vz_mms=cmd.vz_mms or 0.0,
            omega_mrad_s=cmd.omega_mrad_s or 0.0,
            duration_s=cmd.duration_s,
        )

    elif action == "goto_delta":
        ok = await raid.goto_delta(
            dx_mm=cmd.dx_mm or 0.0,
            dz_mm=cmd.dz_mm or 0.0,
            dpsi_mrad=cmd.dpsi_mrad or 0.0,
            max_v_mms=cmd.max_v_mms,
        )
        return {"status": "ok" if ok else "error", "action": "goto_delta"}

    elif action in ("body_pose", "set_body_pose"):
        ok = await raid.set_body_pose(
            dx=cmd.dx or 0.0,
            dy=cmd.dy or 0.0,
            dz=cmd.dz or 0.0,
            roll=cmd.roll or 0.0,
            pitch=cmd.pitch or 0.0,
            yaw=cmd.yaw or 0.0,
        )
        return {"status": "ok" if ok else "error", "action": "set_body_pose"}

    elif action in ("leg_vectors", "set_leg_vectors"):
        ok = await raid.set_leg_vectors(
            leg_mask=cmd.leg_mask if cmd.leg_mask is not None else 0x0F,
            mode=cmd.mode or 0,
            vectors=cmd.vectors or [],
        )
        return {"status": "ok" if ok else "error", "action": "set_leg_vectors"}

    elif action == "reset_odom":
        ok = await raid.reset_odom()
        return {"status": "ok" if ok else "error", "action": "reset_odom"}

    elif action in MOVE_ACTIONS:
        direction = cmd.direction or action
        if direction == "move":
            direction = "forward"
        res = await raid.move_timed(
            direction=direction,
            distance_m=cmd.distance_m,
            duration_s=cmd.duration_s,
            speed_mms=cmd.speed_mms,
        )
        return res

    elif action in ("speed", "set_speed"):
        if cmd.speed_mms is None:
            raise HTTPException(
                status_code=400,
                detail=f"speed_mms (1..{int(MAX_LINEAR_SPEED_MMS)} mm/s) is required for set_speed",
            )
        speed_val = round(max(1.0, min(MAX_LINEAR_SPEED_MMS, float(cmd.speed_mms))), 1)
        ok = await raid.set_speed(speed_val)
        return {"status": "ok" if ok else "error", "action": "set_speed", "speed_mms": speed_val}

    elif action in ("stop", "estop"):
        ok = await raid.stop(immediate=(action == "estop" or bool(cmd.immediate)))
        return {"status": "ok" if ok else "error", "action": "stop"}

    elif action in ("gait", "set_gait"):
        gait_name = (cmd.gait or "push").lower()
        if gait_name not in ("push", "trot", "creep"):
            raise HTTPException(status_code=400, detail=f"Unknown gait: '{gait_name}'. Allowed: push, trot, creep")
        ok = await raid.set_gait(gait_name)
        if ok:
            state_snapshot.current_gait = gait_name
        return {"status": "ok" if ok else "error", "action": "set_gait", "gait": gait_name}

    elif action == "home":
        ok = await raid.home()
        return {"status": "ok" if ok else "error", "action": "home"}

    elif action == "relax":
        ok = await raid.relax()
        return {"status": "ok" if ok else "error", "action": "relax"}

    elif action == "wake":
        ok = await raid.wake()
        return {"status": "ok" if ok else "error", "action": "wake"}

    elif action in ("pose", "set_pose"):
        if not cmd.angles or len(cmd.angles) != 12:
            raise HTTPException(
                status_code=400,
                detail="12 servo angles (RF, LF, RB, LB × [phi, alpha, beta] in degrees) are required for set_pose",
            )
        ok = await raid.set_pose(cmd.angles)
        return {"status": "ok" if ok else "error", "action": "set_pose", "angles": cmd.angles}

    elif action == "emote":
        if not cmd.emote:
            raise HTTPException(status_code=400, detail="emote name is required")
        try:
            ok = await raid.play_emote(cmd.emote)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"status": "ok" if ok else "error", "action": "emote", "emote": cmd.emote}

    elif action in ("led", "set_led"):
        val = 1 if cmd.state else 0
        ok = await raid.set_led(val)
        return {"status": "ok" if ok else "error", "action": "set_led", "state": val}

    elif action in ("photo", "capture_photo"):
        ok = await raid.capture_photo()
        return {"status": "ok" if ok else "error", "action": "photo_request"}

    elif action in ("start_video", "video"):
        ok = await raid.start_video()
        return {"status": "ok" if ok else "error", "action": "start_video"}

    elif action in ("goto", "navigate_to"):
        if cmd.x is None or cmd.y is None:
            raise HTTPException(status_code=400, detail="x and y coordinates are required for navigation")
        ok = await raid.navigate_to(cmd.x, cmd.y)
        return {"status": "ok" if ok else "error", "action": "navigate_to", "target": {"x": cmd.x, "y": cmd.y}}

    elif action == "status":
        return {
            "status": "ok",
            "action": "status",
            "snapshot": state_snapshot.to_dict(),
            "formatted": state_snapshot.format_server_status(),
        }

    elif action == "telemetry":
        if not raid.is_connected:
            return {
                "status": "error",
                "action": "telemetry",
                "detail": "robot not connected",
                "snapshot": state_snapshot.to_dict(),
            }
        seq = state_snapshot.telemetry_seq
        ok = await raid.request_telemetry()
        if not ok:
            return {
                "status": "error",
                "action": "telemetry",
                "detail": "failed to send telemetry request",
                "snapshot": state_snapshot.to_dict(),
            }
        received = await state_snapshot.wait_next_telemetry(seq, timeout=1.0)
        if not received:
            return {
                "status": "error",
                "action": "telemetry",
                "detail": "telemetry timeout (no response from unit)",
                "snapshot": state_snapshot.to_dict(),
            }
        return {
            "status": "ok",
            "action": "telemetry",
            "snapshot": state_snapshot.to_dict(),
            "formatted": state_snapshot.format_telemetry(),
        }

    else:
        raise HTTPException(status_code=400, detail=f"Unknown action: '{action}'")

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse

from config import MAX_LINEAR_SPEED_MMS
from core.emotes import resolve_emote_name
from core.raid import raid

logger = logging.getLogger(__name__)

router = APIRouter()

RC_DEADMAN_TIMEOUT_S = 0.45
RC_MAX_OMEGA_MRAD_S = 1200.0


@router.get("/rc")
@router.get("/rc/")
async def rc_page() -> FileResponse:
    return FileResponse("server/html/rc.html", headers={"Cache-Control": "no-store"})


def _clamp(val: float, limit: float) -> float:
    return max(-limit, min(limit, val))


@router.websocket("/ws/rc")
async def rc_websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    await ws.send_text(json.dumps({
        "type": "config",
        "max_speed_mms": float(MAX_LINEAR_SPEED_MMS),
        "max_omega_mrad_s": RC_MAX_OMEGA_MRAD_S,
    }))

    deadman_task: asyncio.Task[None] | None = None
    emote_task: asyncio.Task[bool] | None = None
    moving = False

    def _is_emote_busy() -> bool:
        return emote_task is not None and not emote_task.done()

    async def _send_busy(busy: bool, emote: str | None = None) -> None:
        try:
            await ws.send_text(json.dumps({
                "type": "busy",
                "busy": busy,
                "emote": emote,
            }))
        except Exception:
            pass

    def _cancel_deadman() -> None:
        nonlocal deadman_task
        if deadman_task and not deadman_task.done():
            deadman_task.cancel()
        deadman_task = None

    def _cancel_emote() -> None:
        nonlocal emote_task
        if emote_task and not emote_task.done():
            emote_task.cancel()
        emote_task = None

    def _arm_deadman() -> None:
        nonlocal deadman_task
        _cancel_deadman()

        async def _watchdog() -> None:
            nonlocal moving
            try:
                await asyncio.sleep(RC_DEADMAN_TIMEOUT_S)
                if moving:
                    moving = False
                    await raid.stop(immediate=False)
            except asyncio.CancelledError:
                pass

        deadman_task = asyncio.create_task(_watchdog())

    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg: dict[str, Any] = json.loads(raw)
            except json.JSONDecodeError:
                continue

            msg_type = str(msg.get("type", "")).lower()

            if msg_type == "emote":
                emote_raw = str(msg.get("emote", "")).strip()
                if not emote_raw:
                    continue
                canonical = resolve_emote_name(emote_raw) or emote_raw.lower()

                # Block any new emote while busy, EXCEPT the easter egg
                if _is_emote_busy() and canonical != "easter":
                    continue

                _cancel_deadman()
                _cancel_emote()
                moving = False

                async def _run_emote(name: str) -> bool:
                    await _send_busy(True, name)
                    try:
                        return await raid.play_emote(name)
                    except asyncio.CancelledError:
                        return False
                    except Exception as exc:
                        logger.warning("rc emote '%s' failed: %s", name, exc)
                        return False
                    finally:
                        if emote_task is asyncio.current_task():
                            await _send_busy(False, None)

                emote_task = asyncio.create_task(_run_emote(canonical))
                continue

            # Reject all other control inputs while an emote is executing
            if _is_emote_busy():
                continue

            if msg_type == "twist":
                vx = _clamp(float(msg.get("vx_mms", 0.0)), float(MAX_LINEAR_SPEED_MMS))
                vz = _clamp(float(msg.get("vz_mms", 0.0)), float(MAX_LINEAR_SPEED_MMS))
                omega = _clamp(float(msg.get("omega_mrad_s", 0.0)), RC_MAX_OMEGA_MRAD_S)

                if abs(vx) < 0.5 and abs(vz) < 0.5 and abs(omega) < 1.0:
                    _cancel_deadman()
                    if moving:
                        moving = False
                        await raid.stop(immediate=False)
                    continue

                moving = True
                _arm_deadman()
                await raid.set_twist(vx_mms=vx, vz_mms=vz, omega_mrad_s=omega)

            elif msg_type == "stop":
                _cancel_deadman()
                moving = False
                await raid.stop(immediate=bool(msg.get("immediate", False)))

            elif msg_type == "home":
                _cancel_deadman()
                moving = False
                await raid.home()

    except WebSocketDisconnect:
        logger.info("RC client disconnected")
    finally:
        _cancel_deadman()
        _cancel_emote()
        if moving:
            await raid.stop(immediate=False)

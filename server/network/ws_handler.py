from __future__ import annotations

import asyncio
import json
import logging
from typing import Any
from base64 import b64decode

from core.raid import raid
from core.state import state_snapshot
from server.network.webrtc_handler import webrtc_handler

logger = logging.getLogger(__name__)


async def handle_ws_message(raw: str) -> dict[str, Any] | None:
    try:
        message = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("received invalid JSON: %s", raw[:200])
        return {"type": "error", "detail": "invalid JSON"}

    msg_type = message.get("type")

    if msg_type == "telemetry":
        await _handle_telemetry(message)
    elif msg_type == "status":
        await _handle_status(message)
    elif msg_type == "webrtc_offer":
        asyncio.create_task(_handle_webrtc_offer(message))
    elif msg_type == "ice_candidate":
        await _handle_ice_candidate(message)
    elif msg_type == "photo_response":
        await _handle_photo_response(message)
    elif msg_type == "text_ack":
        raid.resolve_text_ack(message)
    elif msg_type == "text_response":
        await raid.resolve_text_response(message)
    elif msg_type == "nav_request":
        asyncio.create_task(raid.handle_nav_request(message))

    else:
        logger.warning("unknown message type: %s", msg_type)

    return None


async def _handle_telemetry(message: dict[str, Any]) -> None:
    data = message.get("payload") or message.get("data") or {}
    await state_snapshot.update_telemetry(data)
    logger.debug("telemetry updated")


async def _handle_status(message: dict[str, Any]) -> None:
    payload = message.get("payload") or message
    if "gait" in payload:
        state_snapshot.current_gait = payload["gait"]
    logger.debug("status update: %s", payload)


async def _handle_webrtc_offer(message: dict[str, Any]) -> None:
    sdp = message.get("sdp", "")
    sdp_type = message.get("sdp_type", "offer")
    try:
        answer = await webrtc_handler.handle_offer(sdp, sdp_type)
        await raid.send_webrtc_answer(answer.sdp, answer.type)
    except Exception:
        logger.exception("failed to handle WebRTC offer")


async def _handle_ice_candidate(message: dict[str, Any]) -> None:
    await webrtc_handler.add_ice_candidate(message.get("candidate", {}))


async def _handle_photo_response(message: dict[str, Any]) -> None:
    if message["status"] == "ok" and "image" in message:
        photo_bytes = b64decode(message["image"])
        await state_snapshot.store_frame(photo_bytes)
        logger.info("photo stored in snapshot (%d bytes)", len(photo_bytes))
    elif message["status"] == "error":
        logger.error("photo response error: %s", message["detail"])

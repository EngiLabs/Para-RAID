from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from core.state import state_snapshot
from server.network.webrtc_handler import webrtc_handler

logger = logging.getLogger(__name__)

router = APIRouter()


def _build_map_meta() -> dict[str, Any]:
    pos = state_snapshot.position
    t = state_snapshot.telemetry
    return {
        "type": "meta",
        "pose": {
            "x": pos.x,
            "y": pos.y,
            "z": pos.z,
            "heading": pos.heading,
            "roll": t.imu_roll if state_snapshot.imu_active else 0.0,
            "pitch": t.imu_pitch if state_snapshot.imu_active else 0.0,
        },
        "path": list(state_snapshot.active_path),
        "goal": dict(state_snapshot.nav_goal) if state_snapshot.nav_goal else None,
        "stats": {
            "points_count": webrtc_handler.pipeline.point_cloud.point_count,
            "fps": round(webrtc_handler.pipeline.fps, 1),
            "imu_active": state_snapshot.imu_active,
            "gait": state_snapshot.current_gait,
            "nav_active": state_snapshot.nav_active,
            "model_ready": webrtc_handler.pipeline.model_ready,
            "camera_stalled": state_snapshot.camera_stalled,
            "odometry_frozen": state_snapshot.odometry_frozen,
        },
    }


@router.get("/map")
async def get_map(include_points: bool = True, max_points: int = 5000) -> dict[str, Any]:
    meta = _build_map_meta()
    if include_points:
        meta["points"] = await webrtc_handler.pipeline.get_map_dict(max_items=max(1, min(30000, max_points)))
    return meta


@router.post("/map/clear")
async def clear_map() -> dict[str, str]:
    await webrtc_handler.pipeline.reset_map()
    return {"status": "ok"}


async def map_ws_stream(ws: WebSocket) -> None:
    await ws.accept()
    last_version = -1
    try:
        while True:
            version = await webrtc_handler.pipeline.wait_map_update(last_version, timeout=0.15)
            await ws.send_json(_build_map_meta())
            if version != last_version:
                payload = await webrtc_handler.pipeline.pack_map_binary()
                await ws.send_bytes(payload)
                last_version = version
            else:
                await asyncio.sleep(0.05)
    except (WebSocketDisconnect, RuntimeError):
        pass
    except asyncio.CancelledError:
        pass
    except Exception:
        logger.debug("map WS client disconnected", exc_info=True)

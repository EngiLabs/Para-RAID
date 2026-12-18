from __future__ import annotations

import logging

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse


from core.raid import raid
from core.state import state_snapshot
from server.network.webrtc_handler import webrtc_handler
from server.network.ws_handler import handle_ws_message

from .api import api_router
from .api.map import map_ws_stream
from .map_view import router as map_view_router
from .rc_view import router as rc_view_router
from .video import reset_video_cooldown, router as video_router


logger = logging.getLogger(__name__)

raid.bind_vision(webrtc_handler.pipeline)

app = FastAPI(title="Para-RAID", version="0.1.0", docs_url=None, redoc_url=None, openapi_url=None)

app.include_router(api_router, prefix="/api")
app.include_router(video_router)
app.include_router(map_view_router)
app.include_router(rc_view_router)


@app.websocket("/ws/map")
async def map_websocket_endpoint(ws: WebSocket) -> None:
    await map_ws_stream(ws)


@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    raid.bind(ws)
    await webrtc_handler.pipeline.reset_stream_state()
    reset_video_cooldown()
    await state_snapshot.set_connected(True)
    logger.info("unit connected via WS")

    try:
        while True:
            raw = await ws.receive_text()
            response = await handle_ws_message(raw)
            if response:
                await raid._send_raw(response)
    except WebSocketDisconnect:
        logger.info("unit disconnected")
    finally:
        raid.unbind()
        await webrtc_handler.close()
        reset_video_cooldown()
        await state_snapshot.set_connected(False)


@app.get("/")
async def index_page() -> FileResponse:
    return FileResponse("server/html/index.html", headers={"Cache-Control": "no-store"})


@app.get("/logo.jpg")
async def logo_image() -> FileResponse:
    return FileResponse("server/html/logo.jpg")


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok", "connected": str(state_snapshot.connected)}

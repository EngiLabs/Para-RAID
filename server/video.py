from __future__ import annotations

import asyncio
import time
from typing import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, StreamingResponse

from core.raid import raid
from core.state import state_snapshot
from server.network.webrtc_handler import webrtc_handler

router = APIRouter()

_START_VIDEO_COOLDOWN_S = 20.0
_last_start_attempt: float = 0.0
_start_lock = asyncio.Lock()


def reset_video_cooldown() -> None:
    global _last_start_attempt
    _last_start_attempt = 0.0


async def _ensure_video_started() -> None:
    global _last_start_attempt
    async with _start_lock:
        if not raid.is_connected or webrtc_handler.is_streaming:
            return
        now = time.monotonic()
        if now - _last_start_attempt < _START_VIDEO_COOLDOWN_S:
            return
        _last_start_attempt = now
        await raid.start_video()


def _mjpeg_part(frame: bytes) -> bytes:
    header = (
        b"--frame\r\n"
        b"Content-Type: image/jpeg\r\n"
        + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
    )
    return header + frame + b"\r\n"


async def _frame_stream(request: Request) -> AsyncIterator[bytes]:
    seq, initial = await state_snapshot.get_snapshot_with_seq()
    if initial is not None and webrtc_handler.is_streaming:
        yield _mjpeg_part(initial)

    while not await request.is_disconnected():
        next_seq, frame = await state_snapshot.wait_next_frame_seq(seq, timeout=1.0)
        if frame is not None:
            seq = next_seq
            yield _mjpeg_part(frame)
        else:
            await _ensure_video_started()


@router.get("/video")
async def video_page() -> FileResponse:
    await _ensure_video_started()
    return FileResponse("server/html/video.html", headers={"Cache-Control": "no-store"})


@router.get("/video/stream")
async def video_stream(request: Request) -> StreamingResponse:
    await _ensure_video_started()
    return StreamingResponse(
        _frame_stream(request),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Pragma": "no-cache",
        },
    )

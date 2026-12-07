from __future__ import annotations

import asyncio
import logging
import time

import cv2
from aiortc import RTCPeerConnection, RTCSessionDescription, MediaStreamTrack
from aiortc.contrib.media import MediaRelay

from core.state import state_snapshot
from vision import VisionPipeline

logger = logging.getLogger(__name__)


class WebRTCHandler:
    def __init__(self) -> None:
        self._pc: RTCPeerConnection | None = None
        self._relay = MediaRelay()
        self.pipeline = VisionPipeline()
        self._consume_task: asyncio.Task | None = None
        self._offer_lock = asyncio.Lock()
        self._negotiating = False

    async def handle_offer(self, sdp: str, sdp_type: str) -> RTCSessionDescription:
        async with self._offer_lock:
            self._negotiating = True
            try:
                if self._pc:
                    await self.close()

                pc = RTCPeerConnection()
                self._pc = pc

                @pc.on("track")
                async def on_track(track: MediaStreamTrack):
                    if track.kind == "video" and self._pc is pc:
                        logger.info("video track received from robot")
                        subscribed_track = self._relay.subscribe(track)
                        self._consume_task = asyncio.create_task(self._consume_video(subscribed_track))

                @pc.on("connectionstatechange")
                async def on_state_change():
                    state = pc.connectionState
                    logger.info("WebRTC connection state: %s", state)
                    if state in ("failed", "closed") and self._pc is pc:
                        await self.close()

                offer = RTCSessionDescription(sdp=sdp, type=sdp_type)
                await pc.setRemoteDescription(offer)
                answer = await pc.createAnswer()
                await pc.setLocalDescription(answer)

                if self._pc is not pc:
                    await pc.close()
                    raise RuntimeError("WebRTC connection closed during offer negotiation")

                return pc.localDescription
            finally:
                self._negotiating = False

    @property
    def is_streaming(self) -> bool:
        return self._negotiating or (
            self._pc is not None
            and self._pc.connectionState in ("new", "connecting", "connected")
        )

    async def _consume_video(self, track: MediaStreamTrack) -> None:
        try:
            while True:
                frame = await track.recv()
                frame_ts = time.monotonic()
                img = frame.to_ndarray(format="bgr24")
                valid = await self.pipeline.process_frame(img, ts=frame_ts)
                if valid:
                    ok, buffer = cv2.imencode(".jpg", img)
                    if ok:
                        await state_snapshot.store_frame(buffer.tobytes())
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.info("video stream reading stopped: %s", e)
            await self.pipeline.trigger_stall(reason="WebRTC track stopped")

    async def add_ice_candidate(self, candidate: dict) -> None:
        if not self._pc or not candidate:
            return
        logger.debug("adding ICE candidate: %s", candidate)

    async def close(self) -> None:
        was_streaming = self._consume_task is not None or (
            self._pc is not None and self._pc.connectionState in ("connecting", "connected")
        )
        task = self._consume_task
        self._consume_task = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        pc = self._pc
        self._pc = None
        if pc:
            await pc.close()

        if was_streaming:
            await self.pipeline.trigger_stall(reason="WebRTC connection closed")


webrtc_handler = WebRTCHandler()

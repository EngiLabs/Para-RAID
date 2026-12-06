from __future__ import annotations

import asyncio
import logging
import math
import uuid
from json import dumps as json_dumps
from typing import Any

from fastapi import WebSocket

from config import DIRECTION_ID_MAP, GAIT_MAP, MAX_LINEAR_SPEED_MMS, SECONDS_PER_90_DEG, TEXT_RPC_TIMEOUT
from core.state import state_snapshot
from vision.navigator import Navigator

logger = logging.getLogger(__name__)


class Raid:
    def __init__(self) -> None:
        self._ws: WebSocket | None = None
        self._nav_task: asyncio.Task[bool] | None = None
        self._navigator = Navigator()
        self._pending_text_ack: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._pending_text: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._send_lock: asyncio.Lock = asyncio.Lock()

    def bind(self, ws: WebSocket) -> None:
        self._ws = ws
        logger.info("Raid WS client bound")

    def unbind(self) -> None:
        self._ws = None
        self._cancel_nav_task()
        for store in (self._pending_text_ack, self._pending_text):
            for fut in store.values():
                if not fut.done():
                    fut.set_result({"status": "error", "detail": "unit disconnected"})
            store.clear()
        logger.info("Raid WS client unbound")

    @property
    def is_connected(self) -> bool:
        return self._ws is not None

    def _cancel_nav_task(self) -> None:
        if self._nav_task and not self._nav_task.done():
            self._nav_task.cancel()
        self._nav_task = None
        state_snapshot.nav_active = False

    async def _send_raw(self, message: dict[str, Any]) -> bool:
        async with self._send_lock:
            if not self._ws:
                logger.warning("can't send WS message '%s': no WS connection", message.get("type"))
                return False
            try:
                raw_data = json_dumps(message)
                await self._ws.send_text(raw_data)
                logger.debug("sent WS message: %s", raw_data)
                return True
            except:
                logger.exception("failed to send WS message '%s'", message.get("type"))
                return False

    async def send_command(self, command: str, payload: dict[str, Any] | None = None) -> bool:
        return await self._send_raw({
            "type": "command",
            "action": command,
            "params": payload or {},
        })

    async def send_photo_request(self) -> bool:
        return await self._send_raw({"type": "photo_request"})

    async def start_video(self) -> bool:
        return await self._send_raw({"type": "start_video"})

    async def send_webrtc_answer(self, sdp: str, sdp_type: str) -> bool:
        return await self._send_raw({
            "type": "webrtc_answer",
            "sdp": sdp,
            "sdp_type": sdp_type,
        })

    async def send_text_command(self, text: str, execute: bool = True, wait_execution: bool = True, timeout: float | None = None) -> dict[str, Any]:
        if not self._ws:
            return {"status": "error", "detail": "unit not connected"}

        req_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        ack_fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        done_fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending_text_ack[req_id] = ack_fut
        self._pending_text[req_id] = done_fut

        ok = await self._send_raw({
            "type": "text_command",
            "req_id": req_id,
            "text": text,
            "execute": execute,
        })
        if not ok:
            self._pending_text_ack.pop(req_id, None)
            self._pending_text.pop(req_id, None)
            return {"status": "error", "detail": "failed to send text command to unit"}

        if not wait_execution:
            try:
                ack = await asyncio.wait_for(ack_fut, timeout=timeout or TEXT_RPC_TIMEOUT)
                if ack.get("status") != "ok" or not execute or "execution" in ack:
                    self._pending_text.pop(req_id, None)
                return ack
            except asyncio.TimeoutError:
                self._pending_text.pop(req_id, None)
                return {"status": "error", "detail": "timed out waiting for NLU ack from unit"}
            finally:
                self._pending_text_ack.pop(req_id, None)

        try:
            return await asyncio.wait_for(done_fut, timeout=timeout or TEXT_RPC_TIMEOUT)
        except asyncio.TimeoutError:
            return {"status": "error", "detail": "timed out waiting for NLU response from unit"}
        finally:
            self._pending_text_ack.pop(req_id, None)
            self._pending_text.pop(req_id, None)

    async def wait_text_execution(self, req_id: str, timeout: float | None = None) -> dict[str, Any]:
        fut = self._pending_text.get(req_id)
        if fut is None:
            return {"status": "error", "detail": f"unknown or already completed req_id: {req_id}"}
        try:
            return await asyncio.wait_for(fut, timeout=timeout or TEXT_RPC_TIMEOUT)
        except asyncio.TimeoutError:
            return {"status": "error", "detail": "timed out waiting for chain execution from unit"}
        finally:
            self._pending_text.pop(req_id, None)

    def resolve_text_ack(self, message: dict[str, Any]) -> None:
        req_id = str(message.get("req_id", ""))
        fut = self._pending_text_ack.get(req_id)
        if fut and not fut.done():
            fut.set_result(message)

    async def resolve_text_response(self, message: dict[str, Any]) -> None:
        req_id = str(message.get("req_id", ""))
        for step in message.get("execution") or []:
            act = step.get("action")
            if act == "telemetry":
                if isinstance(step.get("telemetry"), dict):
                    await state_snapshot.update_telemetry(step["telemetry"])
                step["formatted"] = state_snapshot.format_telemetry()
            elif act == "set_speed":
                if "speed_mms" in step:
                    state_snapshot.current_speed_mms = float(step["speed_mms"])
            elif act == "status":
                if "gait" in step:
                    state_snapshot.current_gait = str(step["gait"])
                if "speed_mms" in step:
                    state_snapshot.current_speed_mms = float(step["speed_mms"])
                step["formatted"] = state_snapshot.format_server_status()

        ack_fut = self._pending_text_ack.get(req_id)
        if ack_fut and not ack_fut.done():
            ack_fut.set_result(message)

        done_fut = self._pending_text.get(req_id)
        if done_fut and not done_fut.done():
            done_fut.set_result(message)

    async def set_speed(self, speed_mms: float) -> bool:
        clamped = round(max(1.0, min(MAX_LINEAR_SPEED_MMS, float(speed_mms))), 1)
        state_snapshot.current_speed_mms = clamped
        return await self.send_command("set_speed", {"speed_mms": clamped})

    async def move(self, direction: str, speed_mms: float | None = None) -> bool:
        direction_id = DIRECTION_ID_MAP.get(direction.lower(), 1)
        eff_speed_mms = (
            state_snapshot.current_speed_mms
            if speed_mms is None
            else round(max(1.0, min(MAX_LINEAR_SPEED_MMS, float(speed_mms))), 1)
        )
        payload: dict[str, Any] = {
            "direction": direction_id,
            "speed_mms": eff_speed_mms,
        }
        return await self.send_command("move", payload)

    async def move_timed(
        self,
        direction: str,
        distance_m: float | None = None,
        duration_s: float | None = None,
        speed_mms: float | None = None,
    ) -> dict[str, Any]:
        eff_speed_mms = (
            state_snapshot.current_speed_mms
            if speed_mms is None
            else round(max(1.0, min(MAX_LINEAR_SPEED_MMS, float(speed_mms))), 1)
        )
        direction_id = DIRECTION_ID_MAP.get(direction.lower(), 1)

        payload: dict[str, Any] = {
            "direction": direction_id,
            "speed_mms": eff_speed_mms,
        }
        calc_duration: float | None = None
        if duration_s is not None and duration_s > 0:
            payload["duration_s"] = float(duration_s)
            calc_duration = float(duration_s)
        elif distance_m is not None and distance_m > 0:
            payload["distance_m"] = float(distance_m)
            calc_duration = float(distance_m) / max(eff_speed_mms / 1000.0, 1e-3)

        success = await self.send_command("move", payload)
        if not success:
            return {"status": "error", "detail": "failed to send move command to unit"}

        if calc_duration is not None:
            return {
                "status": "ok",
                "direction": direction,
                "speed_mms": eff_speed_mms,
                "duration_s": round(calc_duration, 2),
                "distance_m": distance_m,
                "timed": True,
            }

        return {
            "status": "ok",
            "direction": direction,
            "speed_mms": eff_speed_mms,
            "timed": False,
        }

    async def set_twist(self, vx_mms: float, vz_mms: float, omega_mrad_s: float = 0.0, duration_s: float | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "vx_mms": float(vx_mms),
            "vz_mms": float(vz_mms),
            "omega_mrad_s": float(omega_mrad_s),
        }
        if duration_s is not None and duration_s > 0:
            payload["duration_s"] = float(duration_s)
        ok = await self.send_command("twist", payload)
        if not ok:
            return {"status": "error", "detail": "failed to send twist command to unit"}
        return {
            "status": "ok",
            "action": "twist",
            "vx_mms": round(float(vx_mms), 1),
            "vz_mms": round(float(vz_mms), 1),
            "omega_mrad_s": round(float(omega_mrad_s), 1),
            "duration_s": round(float(duration_s), 2) if duration_s else None,
            "timed": bool(duration_s and duration_s > 0),
        }

    async def goto_delta(self, dx_mm: float, dz_mm: float, dpsi_mrad: float = 0.0, max_v_mms: float | None = None) -> bool:
        eff_max_v = state_snapshot.current_speed_mms if max_v_mms is None else float(max_v_mms)
        return await self.send_command("goto_delta", {
            "dx_mm": float(dx_mm),
            "dz_mm": float(dz_mm),
            "dpsi_mrad": float(dpsi_mrad),
            "max_v_mms": eff_max_v,
        })

    async def set_body_pose(self, dx: float = 0.0, dy: float = 0.0, dz: float = 0.0, roll: float = 0.0, pitch: float = 0.0, yaw: float = 0.0) -> bool:
        return await self.send_command("set_body_pose", {
            "dx": float(dx),
            "dy": float(dy),
            "dz": float(dz),
            "roll": float(roll),
            "pitch": float(pitch),
            "yaw": float(yaw),
        })

    async def set_leg_vectors(self, leg_mask: int,  mode: int, vectors: list[list[float]]) -> bool:
        self._cancel_nav_task()
        return await self.send_command("set_leg_vectors", {
            "leg_mask": int(leg_mask),
            "mode": int(mode),
            "vectors": vectors,
        })

    async def reset_odom(self) -> bool:
        await state_snapshot.update_position(0.0, 0.0, 0.0)
        return await self.send_command("reset_odom")

    async def stop(self, immediate: bool = False) -> bool:
        self._cancel_nav_task()
        return await self.send_command("stop", {"immediate": immediate})

    async def set_gait(self, gait: str) -> bool:
        gait_name = gait.lower()
        gait_id = GAIT_MAP.get(gait_name, 0)
        return await self.send_command("set_gait", {"gait": gait_name, "gait_id": gait_id})

    async def set_pose(self, angles: list[float]) -> bool:
        if len(angles) != 12:
            raise ValueError(f"set_pose requires 12 angles, got {len(angles)}")
        self._cancel_nav_task()
        return await self.send_command("set_pose", {"angles": [float(a) for a in angles]})

    async def request_telemetry(self) -> bool:
        return await self.send_command("telemetry")

    async def set_led(self, state: bool | int) -> bool:
        return await self.send_command("set_led", {"state": 1 if state else 0})

    async def home(self) -> bool:
        self._cancel_nav_task()
        return await self.send_command("home")

    async def relax(self) -> bool:
        self._cancel_nav_task()
        return await self.send_command("relax")

    async def wake(self) -> bool:
        return await self.send_command("wake")

    async def capture_photo(self) -> bool:
        return await self.send_photo_request()

    async def _run_navigation(self, goal_x: float, goal_y: float) -> bool:
        state_snapshot.nav_active = True
        try:
            pos = state_snapshot.position
            waypoints = await self._navigator.plan_path(pos.x, pos.y, goal_x, goal_y)
            cur_x, cur_y, cur_heading = pos.x, pos.y, pos.heading

            for wp in waypoints[1:]:
                dx = wp.x - cur_x
                dy = wp.y - cur_y
                dist = math.hypot(dx, dy)
                if dist < 0.05:
                    continue

                target_heading = math.degrees(math.atan2(dy, dx))
                delta_deg = ((target_heading - cur_heading + 180.0) % 360.0) - 180.0
                if abs(delta_deg) >= 5.0:
                    turn_dir = "turn_left" if delta_deg > 0 else "turn_right"
                    turn_dur = round((abs(delta_deg) / 90.0) * SECONDS_PER_90_DEG, 2)
                    res = await self.move_timed(turn_dir, duration_s=turn_dur)
                    if res.get("status") != "ok":
                        return False
                    await asyncio.sleep(turn_dur + 0.15)
                    cur_heading = target_heading

                res = await self.move_timed("forward", distance_m=dist)
                if res.get("status") != "ok":
                    return False
                await asyncio.sleep(float(res.get("duration_s", 0.0)) + 0.15)
                cur_x, cur_y = wp.x, wp.y
                await state_snapshot.update_position(cur_x, cur_y, cur_heading)

            return True
        except asyncio.CancelledError:
            await self.send_command("stop")
            raise
        finally:
            state_snapshot.nav_active = False

    async def navigate_to(self, x: float, y: float, wait: bool = False) -> bool:
        if not self._ws:
            return False
        self._cancel_nav_task()
        task = asyncio.create_task(self._run_navigation(float(x), float(y)))
        self._nav_task = task
        if wait:
            try:
                return await task
            except asyncio.CancelledError:
                return False
        return True

    async def handle_nav_request(self, message: dict[str, Any]) -> None:
        req_id = str(message.get("req_id", ""))
        try:
            x = float(message["x"])
            y = float(message["y"])
            ok = await self.navigate_to(x, y, wait=True)
            status = "ok" if ok else "error"
            detail = None if ok else "navigation failed or cancelled"
        except Exception as exc:
            logger.exception("server navigation error")
            status = "error"
            detail = str(exc)

        await self._send_raw({
            "type": "nav_response",
            "req_id": req_id,
            "status": status,
            **({"detail": detail} if detail else {}),
        })


raid = Raid()

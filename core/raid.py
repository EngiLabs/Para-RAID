from __future__ import annotations

import asyncio
import logging
import math
import time
import uuid
from json import dumps as json_dumps
from typing import TYPE_CHECKING, Any

from fastapi import WebSocket

import config
from config import DIRECTION_ID_MAP, GAIT_MAP, MAX_LINEAR_SPEED_MMS, SECONDS_PER_90_DEG, TEXT_RPC_TIMEOUT
from core.state import state_snapshot
from vision.navigator import Navigator, Waypoint

if TYPE_CHECKING:
    from vision.pipeline import VisionPipeline
    from vision.traversability import TraversabilityGrid

logger = logging.getLogger(__name__)


class Raid:
    def __init__(self) -> None:
        self._ws: WebSocket | None = None
        self._nav_task: asyncio.Task[bool] | None = None
        self._navigator = Navigator()
        self._vision_pipeline: VisionPipeline | None = None
        self._pending_text_ack: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._pending_text: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._send_lock: asyncio.Lock = asyncio.Lock()
        self._last_pose: list[float] | None = None

    def bind_vision(self, pipeline: VisionPipeline) -> None:
        self._vision_pipeline = pipeline
        pipeline.register_stall_callback(self.on_camera_stall_changed)

    async def on_camera_stall_changed(self, stalled: bool) -> None:
        if stalled and self._ws is not None:
            await self.send_command("stop", {"immediate": False})

    def _get_traversability_grid(self) -> TraversabilityGrid | None:
        if self._vision_pipeline is not None:
            return self._vision_pipeline.traversability
        return None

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
        await state_snapshot.update_position(0.0, 0.0, 0.0, 0.0)
        if self._vision_pipeline is not None:
            await self._vision_pipeline.reset_map()
        return await self.send_command("reset_odom")

    async def stop(self, immediate: bool = False) -> bool:
        self._cancel_nav_task()
        return await self.send_command("stop", {"immediate": immediate})

    async def set_gait(self, gait: str) -> bool:
        gait_name = gait.lower()
        gait_id = GAIT_MAP.get(gait_name, 0)
        state_snapshot.current_gait = gait_name
        return await self.send_command("set_gait", {"gait": gait_name, "gait_id": gait_id})

    async def set_gait_params(self, gait: str, cycle_ms: int = 1200, lift_mm: int = 26, com_shift_mm: int = 12) -> bool:
        gait_name = gait.lower()
        gait_id = GAIT_MAP.get(gait_name, 0)
        state_snapshot.current_gait = gait_name
        return await self.send_command(
            "set_gait_params",
            {
                "gait": gait_name,
                "gait_id": gait_id,
                "cycle_ms": int(cycle_ms),
                "lift_mm": int(lift_mm),
                "com_shift_mm": int(com_shift_mm),
            },
        )

    async def set_pose(self, angles: list[float]) -> bool:
        if len(angles) != 12:
            raise ValueError(f"set_pose requires 12 angles, got {len(angles)}")
        self._cancel_nav_task()
        pose = [float(a) for a in angles]
        ok = await self.send_command("set_pose", {"angles": pose})
        if ok:
            self._last_pose = pose
        return ok

    async def play_emote(self, name: str) -> bool:
        from core.emotes import (
            EMOTE_KEYFRAMES,
            NEUTRAL_POSE,
            SMOOTH_EASE_EMOTES,
            interpolate_emote_frames,
            resolve_emote_name,
        )

        canonical = resolve_emote_name(name)
        if canonical is None:
            raise ValueError(f"unknown emote: {name!r}")
        self._cancel_nav_task()

        if canonical == "easter":
            if not await self.send_command("home"):
                return False
            self._last_pose = list(NEUTRAL_POSE)
            await asyncio.sleep(0.35)
            # Simultaneously shift CoM opposite to RF (-24,-24 mm -> +33.9 mm margin) and raise RF(0,45,0)
            rf_up_pose = [
                0.0, 45.0, 0.0,
                20.66, -0.01, 89.02,
                20.66, -0.01, 89.02,
                0.0, -9.24, 113.68,
            ]
            if not await self.set_pose(rf_up_pose):
                return False
            await asyncio.sleep(2.0)
            if not await self.send_command("home"):
                return False
            self._last_pose = list(NEUTRAL_POSE)
            return True

        frames = interpolate_emote_frames(
            EMOTE_KEYFRAMES[canonical],
            start_angles=self._last_pose or NEUTRAL_POSE,
            smooth_ease=(canonical in SMOOTH_EASE_EMOTES),
        )
        loop = asyncio.get_running_loop()
        deadline = loop.time()
        for frame in frames:
            pose = [float(a) for a in frame.angles]
            ok = await self.send_command("set_pose", {"angles": pose})
            if not ok:
                return False
            self._last_pose = pose
            deadline += frame.delay_s
            remaining = deadline - loop.time()
            if remaining > 0.0:
                await asyncio.sleep(remaining)
        return True

    async def request_telemetry(self) -> bool:
        return await self.send_command("telemetry")

    async def set_led(self, state: bool | int) -> bool:
        return await self.send_command("set_led", {"state": 1 if state else 0})

    async def home(self) -> bool:
        from core.emotes import NEUTRAL_POSE

        self._cancel_nav_task()
        ok = await self.send_command("home")
        if ok:
            self._last_pose = list(NEUTRAL_POSE)
        return ok

    async def relax(self) -> bool:
        self._cancel_nav_task()
        return await self.send_command("relax")

    async def wake(self) -> bool:
        return await self.send_command("wake")

    async def capture_photo(self) -> bool:
        return await self.send_photo_request()

    @staticmethod
    def _select_lookahead(cur_x: float, cur_y: float, waypoints: list[Waypoint], lookahead_m: float = 0.28) -> Waypoint:
        if not waypoints:
            return Waypoint(cur_x, cur_y)
        for wp in waypoints[1:]:
            if math.hypot(wp.x - cur_x, wp.y - cur_y) >= lookahead_m:
                return wp
        return waypoints[-1]

    async def _scan_surroundings(self, goal_x: float, goal_y: float, grid: TraversabilityGrid) -> list[Waypoint]:
        logger.info("Path blocked; starting in-place 360 deg visual scan")
        for step_idx in range(6):
            await self.set_twist(0.0, 0.0, 650.0)
            await asyncio.sleep(1.1)
            await self.send_command("stop", {"immediate": False})
            await asyncio.sleep(0.35)

            pos = state_snapshot.position
            plan = self._navigator.plan_path_sync(pos.x, pos.y, goal_x, goal_y, grid=grid)
            if plan.found and len(plan.waypoints) >= 2:
                logger.info("Path recovered after scan step %d/6", step_idx + 1)
                return plan.waypoints
        return []

    async def _run_navigation(self, goal_x: float, goal_y: float) -> bool:
        dt = 1.0 / max(1.0, float(config.NAV_LOOP_HZ))
        goal_tol_m = 0.08
        replan_interval_s = 0.5
        max_nav_time_s = 120.0
        ramp_gait_active = False

        await state_snapshot.set_navigation_state(
            active=True,
            path=[],
            goal={"x": round(goal_x, 3), "y": round(goal_y, 3)},
        )

        grid = self._get_traversability_grid()
        start_ts = time.monotonic()
        last_replan_ts = 0.0
        waypoints: list[Waypoint] = []

        try:
            while True:
                now = time.monotonic()
                if now - start_ts > max_nav_time_s:
                    logger.warning("Navigation timed out after %.1fs", max_nav_time_s)
                    return False

                if state_snapshot.camera_stalled:
                    await self.send_command("stop", {"immediate": False})
                    waypoints = []
                    while state_snapshot.camera_stalled:
                        if time.monotonic() - start_ts > max_nav_time_s:
                            logger.warning("Navigation timed out while waiting for camera recovery")
                            return False
                        await asyncio.sleep(dt)
                    last_replan_ts = 0.0
                    continue

                pos = state_snapshot.position
                dist_to_goal = math.hypot(goal_x - pos.x, goal_y - pos.y)
                if dist_to_goal <= goal_tol_m:
                    logger.info("Navigation goal (%.2f, %.2f) reached (err=%.3fm)", goal_x, goal_y, dist_to_goal)
                    return True

                # 1  IMU tilt safety & ramp gait adaptation (ONLY when IMU is active)
                tilt_deg = 0.0
                if state_snapshot.imu_active:
                    tilt_deg = max(abs(state_snapshot.telemetry.imu_roll), abs(state_snapshot.telemetry.imu_pitch))
                    if tilt_deg > config.CLIMB_MAX_SLOPE_DEG:
                        logger.warning(
                            "IMU tilt %.1f deg exceeds limit %.1f deg -> emergency stop",
                            tilt_deg,
                            config.CLIMB_MAX_SLOPE_DEG,
                        )
                        await self.send_command("stop", {"immediate": True})
                        return False

                # 2  plan or replan path (periodic, on newly detected obstacle, or visual slip warning)
                if not waypoints \
                    or (now - last_replan_ts) >= replan_interval_s \
                    or state_snapshot.slip_warning \
                    or (grid is not None and not self._navigator.is_path_clear(waypoints, grid)):
                    plan = self._navigator.plan_path_sync(pos.x, pos.y, goal_x, goal_y, grid=grid)
                    last_replan_ts = now
                    if plan.found and len(plan.waypoints) >= 2:
                        waypoints = plan.waypoints
                    elif grid is not None:
                        await self.send_command("stop", {"immediate": False})
                        waypoints = await self._scan_surroundings(goal_x, goal_y, grid)
                        if not waypoints:
                            logger.warning("no traversable path found to (%.2f, %.2f)", goal_x, goal_y)
                            return False
                    else:
                        return False

                    await state_snapshot.set_navigation_state(
                        active=True,
                        path=[wp.to_dict() for wp in waypoints],
                        goal={"x": round(goal_x, 3), "y": round(goal_y, 3)},
                    )

                # 3  select lookahead target and adapt gait for ramps
                target_wp = self._select_lookahead(pos.x, pos.y, waypoints, lookahead_m=0.28)
                on_ramp_now = target_wp.on_ramp or (state_snapshot.imu_active and tilt_deg > 6.0)
                if on_ramp_now and not ramp_gait_active:
                    await self.set_gait_params("creep", cycle_ms=1200, lift_mm=45, com_shift_mm=12)
                    ramp_gait_active = True
                elif not on_ramp_now and ramp_gait_active and (not state_snapshot.imu_active or tilt_deg <= 4.0):
                    await self.set_gait_params("push", cycle_ms=1200, lift_mm=26, com_shift_mm=12)
                    ramp_gait_active = False

                # 4  compute SET_TWIST velocity command (turn-first so front camera sees ahead)
                dx = target_wp.x - pos.x
                dy = target_wp.y - pos.y
                target_heading = math.degrees(math.atan2(dy, dx))
                err_deg = ((target_heading - pos.heading + 180.0) % 360.0) - 180.0
                err_rad = math.radians(err_deg)

                kp_omega = 1.6
                omega_mrad_s = max(-950.0, min(950.0, kp_omega * err_rad * 1000.0))

                if abs(err_deg) > 35.0:
                    vx_mms = 0.0
                    vz_mms = 0.0
                else:
                    base_v = min(float(state_snapshot.current_speed_mms), float(MAX_LINEAR_SPEED_MMS))
                    if ramp_gait_active:
                        base_v = min(base_v, 60.0)
                    slowdown = min(1.0, dist_to_goal / 0.25)
                    align_factor = max(0.25, math.cos(err_rad))
                    vx_mms = 0.0
                    vz_mms = max(20.0, base_v * slowdown * align_factor)

                res = await self.set_twist(vx_mms=vx_mms, vz_mms=vz_mms, omega_mrad_s=omega_mrad_s)
                if res.get("status") != "ok":
                    return False

                await asyncio.sleep(dt)
        except asyncio.CancelledError:
            await self.send_command("stop", {"immediate": False})
            raise
        finally:
            await self.send_command("stop", {"immediate": False})
            if ramp_gait_active:
                await self.set_gait_params("push", cycle_ms=1200, lift_mm=26, com_shift_mm=12)
            await state_snapshot.set_navigation_state(active=False, path=[], goal=None)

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

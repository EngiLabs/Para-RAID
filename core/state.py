from __future__ import annotations

import asyncio
import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from config import DEFAULT_SPEED_MMS


@dataclass
class Telemetry:
    imu_accel: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    imu_gyro: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    imu_roll: float = .0
    imu_pitch: float = .0
    imu_yaw: float = .0
    odom_delta: dict[str, int] = field(default_factory=lambda: {"dx_mm": 0, "dz_mm": 0, "dpsi_mrad": 0})
    status_flags: int = 0


@dataclass
class Position:
    x: float = .0
    y: float = .0
    z: float = .0
    heading: float = .0


@dataclass
class PoseSample:
    ts: float
    x: float
    y: float
    z: float
    heading: float
    roll: float
    pitch: float


def _interp_angle_deg(a0: float, a1: float, t: float) -> float:
    diff = ((a1 - a0 + 180.0) % 360.0) - 180.0
    return ((a0 + diff * t + 180.0) % 360.0) - 180.0


@dataclass
class Snapshot:
    connected: bool = False
    telemetry: Telemetry = field(default_factory=Telemetry)
    position: Position = field(default_factory=Position)
    current_gait: str = "push"
    current_speed_mms: float = DEFAULT_SPEED_MMS
    nav_active: bool = False
    imu_active: bool = False
    slip_warning: bool = False
    camera_stalled: bool = False
    odometry_frozen: bool = False
    vision_fps: float = 0.0
    map_point_count: int = 0
    active_path: list[dict[str, Any]] = field(default_factory=list)
    nav_goal: dict[str, float] | None = None
    map_points: list[dict[str, Any]] = field(default_factory=list)
    saved_points: dict[str, Position] = field(default_factory=dict)
    last_frame: bytes | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    _last_imu_ts: float | None = field(default=None, repr=False)
    _imu_initialized: bool = field(default=False, repr=False)
    _last_telemetry_ts: float | None = field(default=None, repr=False)
    _telemetry_seq: int = field(default=0, repr=False)
    _telemetry_cond: asyncio.Condition = field(default_factory=asyncio.Condition, repr=False)
    _frame_seq: int = field(default=0, repr=False)
    _frame_cond: asyncio.Condition = field(default_factory=asyncio.Condition, repr=False)
    _pose_history: deque[PoseSample] = field(default_factory=lambda: deque(maxlen=256), repr=False)
    _raw_odom_pos: Position = field(default_factory=Position, repr=False)
    _raw_odom_history: deque[PoseSample] = field(default_factory=lambda: deque(maxlen=256), repr=False)

    @property
    def telemetry_seq(self) -> int:
        return self._telemetry_seq

    def telemetry_age_s(self) -> float | None:
        if self._last_telemetry_ts is None:
            return None
        return round(max(0.0, time.monotonic() - self._last_telemetry_ts), 2)

    async def update_telemetry(self, data: dict[str, Any]) -> None:
        async with self._lock:
            imu = data.get("imu") if isinstance(data.get("imu"), dict) else {}
            accel = self._vec3(imu.get("accel", data.get("imu_accel", self.telemetry.imu_accel)))
            gyro = self._vec3(imu.get("gyro", data.get("imu_gyro", self.telemetry.imu_gyro)))

            now = time.monotonic()
            dt = 0.0 if self._last_imu_ts is None else min(max(now - self._last_imu_ts, 0.0), 1.0)
            self._last_imu_ts = now
            self._last_telemetry_ts = now
            self._telemetry_seq += 1

            accel_norm = math.sqrt(accel[0] ** 2 + accel[1] ** 2 + accel[2] ** 2)
            gyro_norm = math.sqrt(gyro[0] ** 2 + gyro[1] ** 2 + gyro[2] ** 2)
            if accel_norm > 1e-3 or gyro_norm > 1e-3:
                self.imu_active = True

            if not self.odometry_frozen:
                roll, pitch, yaw = self._estimate_orientation(accel, gyro, dt)
            else:
                roll, pitch, yaw = self.telemetry.imu_roll, self.telemetry.imu_pitch, self.telemetry.imu_yaw
            roll = float(data.get("imu_roll", roll))
            pitch = float(data.get("imu_pitch", pitch))
            yaw = float(data.get("imu_yaw", yaw))

            odom = data.get("odom_delta") if isinstance(data.get("odom_delta"), dict) else {}
            dx_mm = int(odom.get("dx_mm", 0))
            dz_mm = int(odom.get("dz_mm", 0))
            dpsi_mrad = int(odom.get("dpsi_mrad", 0))
            status_flags = int(data.get("status_flags", self.telemetry.status_flags))

            if not self.odometry_frozen and (dx_mm != 0 or dz_mm != 0 or dpsi_mrad != 0):
                dpsi_rad = dpsi_mrad * 0.001
                mid_raw = math.radians(self._raw_odom_pos.heading) + 0.5 * dpsi_rad
                raw_dx_w = (dz_mm * math.cos(mid_raw) + dx_mm * math.sin(mid_raw)) * 0.001
                raw_dy_w = (dz_mm * math.sin(mid_raw) - dx_mm * math.cos(mid_raw)) * 0.001
                raw_heading = ((self._raw_odom_pos.heading + math.degrees(dpsi_rad) + 180.0) % 360.0) - 180.0
                self._raw_odom_pos = Position(
                    x=round(self._raw_odom_pos.x + raw_dx_w, 4),
                    y=round(self._raw_odom_pos.y + raw_dy_w, 4),
                    heading=round(raw_heading, 2),
                    z=self._raw_odom_pos.z,
                )

                mid_rad = math.radians(self.position.heading) + 0.5 * dpsi_rad
                dx_world_m = (dz_mm * math.cos(mid_rad) + dx_mm * math.sin(mid_rad)) * 0.001
                dy_world_m = (dz_mm * math.sin(mid_rad) - dx_mm * math.cos(mid_rad)) * 0.001
                new_heading = ((self.position.heading + math.degrees(dpsi_rad) + 180.0) % 360.0) - 180.0
                self.position = Position(
                    x=round(self.position.x + dx_world_m, 4),
                    y=round(self.position.y + dy_world_m, 4),
                    heading=round(new_heading, 2),
                    z=self.position.z,
                )

            self.telemetry = Telemetry(
                imu_accel=accel,
                imu_gyro=gyro,
                imu_roll=roll,
                imu_pitch=pitch,
                imu_yaw=yaw,
                odom_delta={"dx_mm": dx_mm, "dz_mm": dz_mm, "dpsi_mrad": dpsi_mrad},
                status_flags=status_flags,
            )
            if not self.odometry_frozen:
                self._record_pose_sample_unlocked(now)
                self._record_raw_odom_sample_unlocked(now)
        async with self._telemetry_cond:
            self._telemetry_cond.notify_all()

    async def wait_next_telemetry(self, after_seq: int, timeout: float = 1.0) -> bool:
        async def _wait() -> None:
            async with self._telemetry_cond:
                await self._telemetry_cond.wait_for(lambda: self._telemetry_seq > after_seq)

        try:
            await asyncio.wait_for(_wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    @staticmethod
    def _vec3(values: Any) -> list[float]:
        if isinstance(values, (list, tuple)) and len(values) >= 3:
            return [float(values[0]), float(values[1]), float(values[2])]
        return [0.0, 0.0, 0.0]

    def _estimate_orientation(self, accel: list[float], gyro: list[float], dt: float) -> tuple[float, float, float]:
        ax, ay, az = accel
        gx, gy, gz = gyro

        roll = self.telemetry.imu_roll + math.degrees(gx) * dt
        pitch = self.telemetry.imu_pitch + math.degrees(gy) * dt
        yaw = ((self.telemetry.imu_yaw + math.degrees(gz) * dt + 180.0) % 360.0) - 180.0

        accel_norm = math.sqrt(ax * ax + ay * ay + az * az)
        if accel_norm > 1e-3:
            roll_acc = math.degrees(math.atan2(ay, math.hypot(ax, az)))
            pitch_acc = math.degrees(math.atan2(-ax, math.hypot(ay, az)))
            if not self._imu_initialized:
                roll, pitch = roll_acc, pitch_acc
                self._imu_initialized = True
            else:
                alpha = 0.98
                roll = alpha * roll + (1.0 - alpha) * roll_acc
                pitch = alpha * pitch + (1.0 - alpha) * pitch_acc

        return round(roll, 2), round(pitch, 2), round(yaw, 2)

    def _record_pose_sample_unlocked(self, ts: float | None = None) -> None:
        self._pose_history.append(
            PoseSample(
                ts=time.monotonic() if ts is None else ts,
                x=self.position.x,
                y=self.position.y,
                z=self.position.z,
                heading=self.position.heading,
                roll=self.telemetry.imu_roll if self.imu_active else 0.0,
                pitch=self.telemetry.imu_pitch if self.imu_active else 0.0,
            )
        )

    def _record_raw_odom_sample_unlocked(self, ts: float | None = None) -> None:
        self._raw_odom_history.append(
            PoseSample(
                ts=time.monotonic() if ts is None else ts,
                x=self._raw_odom_pos.x,
                y=self._raw_odom_pos.y,
                z=self._raw_odom_pos.z,
                heading=self._raw_odom_pos.heading,
                roll=self.telemetry.imu_roll if self.imu_active else 0.0,
                pitch=self.telemetry.imu_pitch if self.imu_active else 0.0,
            )
        )

    def _interp_history(self, history: deque[PoseSample], fallback: Position, ts: float) -> PoseSample:
        if not history:
            return PoseSample(
                ts=ts,
                x=fallback.x,
                y=fallback.y,
                z=fallback.z,
                heading=fallback.heading,
                roll=self.telemetry.imu_roll if self.imu_active else 0.0,
                pitch=self.telemetry.imu_pitch if self.imu_active else 0.0,
            )
        if ts <= history[0].ts:
            return history[0]
        if ts >= history[-1].ts:
            return history[-1]
        prev = history[0]
        for cur in history:
            if cur.ts >= ts:
                span = cur.ts - prev.ts
                if span <= 1e-6:
                    return cur
                t = (ts - prev.ts) / span
                return PoseSample(
                    ts=ts,
                    x=prev.x + (cur.x - prev.x) * t,
                    y=prev.y + (cur.y - prev.y) * t,
                    z=prev.z + (cur.z - prev.z) * t,
                    heading=_interp_angle_deg(prev.heading, cur.heading, t),
                    roll=prev.roll + (cur.roll - prev.roll) * t,
                    pitch=prev.pitch + (cur.pitch - prev.pitch) * t,
                )
            prev = cur
        return history[-1]

    def get_pose_at(self, ts: float) -> PoseSample:
        return self._interp_history(self._pose_history, self.position, ts)

    def get_raw_odom_at(self, ts: float) -> PoseSample:
        return self._interp_history(self._raw_odom_history, self._raw_odom_pos, ts)

    def is_robot_idle(self) -> bool:
        """True when robot telemetry is fresh and MCU explicitly reports IDLE + zero odom_delta."""
        age = self.telemetry_age_s()
        if not self.connected or age is None or age > 1.0:
            return False
        odom = self.telemetry.odom_delta
        odom_zero = odom.get("dx_mm", 0) == 0 and odom.get("dz_mm", 0) == 0 and odom.get("dpsi_mrad", 0) == 0
        mcu_idle = (self.telemetry.status_flags & 1) == 0
        return odom_zero and mcu_idle

    async def update_position(self, x: float, y: float, heading: float, z: float | None = None) -> None:
        async with self._lock:
            new_pos = Position(
                x=round(float(x), 4),
                y=round(float(y), 4),
                heading=round(((float(heading) + 180.0) % 360.0) - 180.0, 2),
                z=self.position.z if z is None else round(float(z), 4),
            )
            self.position = new_pos
            self._raw_odom_pos = new_pos
            self._record_pose_sample_unlocked()
            self._record_raw_odom_sample_unlocked()

    async def update_fused_pose(self, x: float, y: float, heading: float, z: float = 0.0, slip_warning: bool = False) -> None:
        async with self._lock:
            if self.odometry_frozen:
                return
            self.position = Position(
                x=round(float(x), 4),
                y=round(float(y), 4),
                heading=round(((float(heading) + 180.0) % 360.0) - 180.0, 2),
                z=round(float(z), 4),
            )
            self.slip_warning = bool(slip_warning)
            self._record_pose_sample_unlocked()

    async def set_camera_stalled(self, stalled: bool) -> bool:
        async with self._lock:
            flag = bool(stalled)
            changed = (self.camera_stalled != flag) or (self.odometry_frozen != flag)
            self.camera_stalled = flag
            self.odometry_frozen = flag
            if not flag:
                self._last_imu_ts = time.monotonic()
            return changed

    async def set_navigation_state(
        self,
        active: bool,
        path: list[dict[str, Any]] | None = None,
        goal: dict[str, float] | None = None,
    ) -> None:
        async with self._lock:
            self.nav_active = active
            if path is not None:
                self.active_path = list(path)
            if goal is not None or not active:
                self.nav_goal = goal if active else None

    async def set_connected(self, status: bool) -> None:
        async with self._lock:
            self.connected = status

    @property
    def frame_seq(self) -> int:
        return self._frame_seq

    async def store_frame(self, frame_bytes: bytes) -> None:
        async with self._lock:
            self.last_frame = frame_bytes
            self._frame_seq += 1
        async with self._frame_cond:
            self._frame_cond.notify_all()

    async def get_snapshot_with_seq(self) -> tuple[int, bytes | None]:
        async with self._lock:
            return self._frame_seq, self.last_frame

    async def get_snapshot(self) -> bytes | None:
        _, frame = await self.get_snapshot_with_seq()
        return frame

    async def wait_next_frame_seq(self, after_seq: int, timeout: float = 2.0) -> tuple[int, bytes | None]:
        async def _wait() -> None:
            async with self._frame_cond:
                await self._frame_cond.wait_for(lambda: self._frame_seq > after_seq)

        try:
            await asyncio.wait_for(_wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return after_seq, None
        return await self.get_snapshot_with_seq()

    async def wait_next_frame(self, after_seq: int, timeout: float = 2.0) -> bytes | None:
        _, frame = await self.wait_next_frame_seq(after_seq, timeout=timeout)
        return frame

    def to_dict(self) -> dict[str, Any]:
        age_s = self.telemetry_age_s()
        return {
            "connected": self.connected,
            "telemetry_received": age_s is not None,
            "telemetry_age_s": age_s,
            "telemetry": {
                "imu_accel": list(self.telemetry.imu_accel),
                "imu_gyro": list(self.telemetry.imu_gyro),
                "imu_roll": self.telemetry.imu_roll,
                "imu_pitch": self.telemetry.imu_pitch,
                "imu_yaw": self.telemetry.imu_yaw,
                "odom_delta": dict(self.telemetry.odom_delta),
                "status_flags": self.telemetry.status_flags,
            },
            "position": {
                "x": self.position.x,
                "y": self.position.y,
                "z": self.position.z,
                "heading": self.position.heading,
            },
            "current_gait": self.current_gait,
            "current_speed_mms": self.current_speed_mms,
            "nav_active": self.nav_active,
            "imu_active": self.imu_active,
            "slip_warning": self.slip_warning,
            "camera_stalled": self.camera_stalled,
            "odometry_frozen": self.odometry_frozen,
            "vision_fps": round(self.vision_fps, 1),
            "map_point_count": self.map_point_count,
            "active_path": list(self.active_path),
            "nav_goal": dict(self.nav_goal) if self.nav_goal else None,
            "has_frame": self.last_frame is not None
        }

    def format_server_status(self) -> str:
        age_s = self.telemetry_age_s()
        telem_state = f"{age_s:.1f}s ago" if age_s is not None else "no data yet"
        cam_state = "STALLED (frozen)" if self.camera_stalled else ("yeah" if self.last_frame is not None else "nope")
        return (
            f"unit WS: {'connected' if self.connected else 'disconnected'}\n"
            f"gait: {self.current_gait} | speed: {self.current_speed_mms:g} mm/s\n"
            f"telemetry stream: {telem_state}\n"
            f"camera cache: {cam_state}"
        )

    def format_telemetry(self) -> str:
        t = self.telemetry
        age_s = self.telemetry_age_s()
        freshness = f"{age_s:.1f}s ago" if age_s is not None else "never received"
        return (
            f"freshness: {freshness}\n"
            f"IMU: R={t.imu_roll:.1f}° P={t.imu_pitch:.1f}° Y={t.imu_yaw:.1f}°\n"
            f"IMU acceleration: {t.imu_accel} | gyro: {t.imu_gyro}\n"
            f"position: ({self.position.x:.2f}, {self.position.y:.2f}) H={self.position.heading:.1f}°"
        )

    def format_status(self) -> str:
        return f"{self.format_server_status()}\n{self.format_telemetry()}"


state_snapshot = Snapshot()

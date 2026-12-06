from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import cv2
import numpy as np

import config
from core.state import state_snapshot
from vision.camera_model import CameraModel, compose_pose_4x4
from vision.odometry import HybridOdometry
from vision.slam import MapUpdateStats, PointCloudMap
from vision.traversability import TraversabilityGrid

logger = logging.getLogger(__name__)


class VisionPipeline:
    """Depth Anything V2 -> Hybrid VO -> 3D PointCloud + 2.5D Costmap pipeline"""

    def __init__(self) -> None:
        self._model: Any = None
        self._processor: Any = None
        self._torch: Any = None
        self._device: str = config.DEPTH_DEVICE
        self._use_fp16: bool = config.DEPTH_FP16
        self._model_ready: bool = False

        self.camera = CameraModel(
            hfov_deg=config.CAMERA_HFOV_DEG,
            camera_height_m=config.CAMERA_HEIGHT_M,
            camera_pitch_deg=config.CAMERA_PITCH_DEG,
            min_range_m=config.DEPTH_MIN_RANGE_M,
            max_range_m=config.DEPTH_MAX_RANGE_M,
            ransac_floor_align=config.RANSAC_FLOOR_ALIGN,
        )
        self.odometry = HybridOdometry(self.camera)
        self.point_cloud = PointCloudMap(
            voxel_size_m=config.MAP_VOXEL_SIZE_M,
            max_points=config.MAP_MAX_POINTS,
            point_ttl_s=config.MAP_POINT_TTL_S,
        )
        self.traversability = TraversabilityGrid(
            cell_size_m=config.GRID_CELL_SIZE_M,
            grid_size_m=config.GRID_SIZE_M,
            robot_radius_m=config.ROBOT_RADIUS_M,
            climb_max_slope_deg=config.CLIMB_MAX_SLOPE_DEG,
            climb_max_step_m=config.CLIMB_MAX_STEP_M,
            obstacle_min_height_m=config.OBSTACLE_MIN_HEIGHT_M,
            robot_clearance_height_m=config.ROBOT_CLEARANCE_HEIGHT_M,
        )

        self._queue: asyncio.Queue[tuple[np.ndarray, float]] = asyncio.Queue(maxsize=1)
        self._worker_task: asyncio.Task[None] | None = None
        self._map_lock = asyncio.Lock()
        self._map_cond = asyncio.Condition()
        self._fps_ema: float = 0.0
        self._last_frame_done_ts: float | None = None
        self._prev_gray_smooth: np.ndarray | None = None
        self._prev_depth_smooth: np.ndarray | None = None

    @property
    def model_ready(self) -> bool:
        return self._model_ready

    @property
    def fps(self) -> float:
        return self._fps_ema

    def load_model(self, device: str | None = None) -> None:
        target_device = device or config.DEPTH_DEVICE
        try:
            import torch
            from transformers import AutoImageProcessor, AutoModelForDepthEstimation
        except ImportError as exc:
            logger.warning(
                "Depth Anything V2 dependencies not installed (%s); vision inference disabled until torch & transformers are installed",
                exc,
            )
            self._model_ready = False
            return

        self._torch = torch
        if target_device.startswith("cuda") and not torch.cuda.is_available():
            logger.warning("CUDA requested (%s) but not available; falling back to CPU", target_device)
            target_device = "cpu"
        self._device = target_device
        self._use_fp16 = bool(config.DEPTH_FP16 and target_device.startswith("cuda"))

        logger.info("loading Depth Anything V2 '%s' onto %s (fp16=%s)...", config.DEPTH_MODEL_ID, self._device, self._use_fp16)
        self._processor = AutoImageProcessor.from_pretrained(config.DEPTH_MODEL_ID)
        dtype = torch.float16 if self._use_fp16 else torch.float32
        self._model = AutoModelForDepthEstimation.from_pretrained(
            config.DEPTH_MODEL_ID,
            torch_dtype=dtype,
        ).to(self._device)
        self._model.eval()

        # warmup pass with a dummy 480x640 RGB frame
        dummy = np.zeros((480, 640, 3), dtype=np.uint8)
        _ = self._run_inference(dummy)
        self._model_ready = True
        logger.info("Depth Anything V2 loaded and warmed up on %s", self._device)

    async def start(self) -> None:
        if self._worker_task and not self._worker_task.done():
            return
        self._worker_task = asyncio.create_task(self._inference_loop())

    async def stop(self) -> None:
        task = self._worker_task
        self._worker_task = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def reset_map(self) -> None:
        async with self._map_lock:
            self.point_cloud.clear()
            self.traversability.reset()
            self.odometry.reset(0.0, 0.0, 0.0, 0.0)
            self._prev_gray_smooth = None
            self._prev_depth_smooth = None
            state_snapshot.map_point_count = 0
        async with self._map_cond:
            self._map_cond.notify_all()

    async def process_frame(self, frame: np.ndarray, ts: float | None = None) -> None:
        frame_ts = time.monotonic() if ts is None else float(ts)
        if self._queue.full():
            try:
                self._queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        await self._queue.put((frame, frame_ts))

    async def _inference_loop(self) -> None:
        while True:
            frame, frame_ts = await self._queue.get()
            if not self._model_ready:
                continue
            try:
                depth_m = await asyncio.to_thread(self._run_inference, frame)
                if depth_m is not None:
                    await self.process_depth_direct(frame, depth_m, frame_ts)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("VisionPipeline frame processing error")

    def _run_inference(self, bgr_frame: np.ndarray) -> np.ndarray | None:
        if self._model is None or self._processor is None or self._torch is None:
            return None
        torch = self._torch
        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        h, w = rgb.shape[:2]

        inputs = self._processor(images=rgb, return_tensors="pt")
        pixel_values = inputs["pixel_values"].to(self._device)
        if self._use_fp16:
            pixel_values = pixel_values.half()

        with torch.inference_mode():
            outputs = self._model(pixel_values=pixel_values)
            predicted_depth = outputs.predicted_depth
            prediction = torch.nn.functional.interpolate(
                predicted_depth.unsqueeze(1),
                size=(h, w),
                mode="bicubic",
                align_corners=False,
            ).squeeze(1)

        depth_m = prediction[0].float().cpu().numpy().astype(np.float32, copy=False)
        if config.DEPTH_SCALE != 1.0:
            depth_m = depth_m * float(config.DEPTH_SCALE)
        return depth_m

    def _smooth_depth_temporal(self, bgr_frame: np.ndarray, depth_m: np.ndarray) -> np.ndarray:
        """motion-aware EMA depth filter: suppresses static flicker without smearing moving objects"""
        gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY) if bgr_frame.ndim == 3 else bgr_frame
        if (
            self._prev_depth_smooth is None
            or self._prev_gray_smooth is None
            or self._prev_depth_smooth.shape != depth_m.shape
            or self._prev_gray_smooth.shape != gray.shape
        ):
            self._prev_gray_smooth = gray
            self._prev_depth_smooth = depth_m.copy()
            return depth_m

        diff = cv2.absdiff(gray, self._prev_gray_smooth).astype(np.float32)
        # static pixels (diff <= 10): alpha = 0.25; changed pixels (diff >= 28): alpha = 1.0
        alpha = np.clip((diff - 10.0) / 18.0, 0.0, 1.0) * 0.75 + 0.25
        valid_prev = np.isfinite(self._prev_depth_smooth)
        valid_cur = np.isfinite(depth_m)
        blended = np.where(
            valid_prev & valid_cur,
            (1.0 - alpha) * self._prev_depth_smooth + alpha * depth_m,
            depth_m,
        ).astype(np.float32, copy=False)

        self._prev_gray_smooth = gray
        self._prev_depth_smooth = blended.copy()
        return blended

    async def process_depth_direct(
        self,
        bgr_frame: np.ndarray,
        depth_m: np.ndarray,
        frame_ts: float | None = None,
    ) -> MapUpdateStats:
        """run VO + 3D unprojection + PointCloudMap + TraversabilityGrid for a depth map"""
        ts = time.monotonic() if frame_ts is None else float(frame_ts)
        pose_sample = state_snapshot.get_pose_at(ts)

        def _sync_geometry() -> tuple[Any, MapUpdateStats]:
            smooth_depth = self._smooth_depth_temporal(bgr_frame, depth_m)
            odom_est = self.odometry.step(
                bgr_frame=bgr_frame,
                depth_m=smooth_depth,
                odom_x=pose_sample.x,
                odom_y=pose_sample.y,
                odom_heading_deg=pose_sample.heading,
                imu_active=state_snapshot.imu_active,
                imu_roll_deg=pose_sample.roll,
                imu_pitch_deg=pose_sample.pitch,
                imu_yaw_deg=state_snapshot.telemetry.imu_yaw,
            )

            pts_body, colors_rgb = self.camera.depth_to_body_points(
                depth_m=smooth_depth,
                bgr_frame=bgr_frame,
                stride=config.VISION_STRIDE,
                update_floor_align=not state_snapshot.imu_active,
            )

            T_bw = compose_pose_4x4(
                x=odom_est.x,
                y=odom_est.y,
                z=odom_est.z,
                heading_deg=odom_est.heading_deg,
                roll_deg=odom_est.roll_deg,
                pitch_deg=odom_est.pitch_deg,
            )
            pts_world = self.camera.body_to_world_points(pts_body, T_bw)

            T_cb = self.camera.cam_to_body_matrix()
            T_cw = T_bw @ T_cb
            T_wc = np.linalg.inv(T_cw).astype(np.float32)
            h, w = smooth_depth.shape[:2]
            intr = self.camera.intrinsics_for(w, h)

            stats = self.point_cloud.update(
                pts_world=pts_world,
                colors_rgb=colors_rgb,
                camera_model=self.camera,
                world_to_cam_4x4=T_wc,
                intrinsics=intr,
                depth_m=smooth_depth,
                traversability=self.traversability,
                robot_z=odom_est.z,
                now_ts=ts,
            )
            return odom_est, stats

        async with self._map_lock:
            odom_est, stats = await asyncio.to_thread(_sync_geometry)

        now = time.monotonic()
        if self._last_frame_done_ts is not None:
            dt = max(now - self._last_frame_done_ts, 1e-4)
            inst_fps = 1.0 / dt
            self._fps_ema = inst_fps if self._fps_ema == 0.0 else (0.8 * self._fps_ema + 0.2 * inst_fps)
        self._last_frame_done_ts = now

        state_snapshot.vision_fps = self._fps_ema
        state_snapshot.map_point_count = stats.total_points
        await state_snapshot.update_fused_pose(
            x=odom_est.x,
            y=odom_est.y,
            heading=odom_est.heading_deg,
            z=odom_est.z,
            slip_warning=odom_est.slip_warning,
        )

        async with self._map_cond:
            self._map_cond.notify_all()
        return stats

    async def wait_map_update(self, after_version: int, timeout: float = 0.25) -> int:
        async def _wait() -> None:
            async with self._map_cond:
                await self._map_cond.wait_for(lambda: self.point_cloud.version > after_version)

        try:
            await asyncio.wait_for(_wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        return self.point_cloud.version

    async def pack_map_binary(self) -> bytes:
        async with self._map_lock:
            return self.point_cloud.pack_binary()

    async def get_map_dict(self, max_items: int = 5000) -> list[dict[str, float | int]]:
        async with self._map_lock:
            return self.point_cloud.get_map_as_dict(max_items=max_items)

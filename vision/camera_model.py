from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


def rotation_x(rad: float) -> np.ndarray:
    c, s = math.cos(rad), math.sin(rad)
    return np.array(
        [
            [1.0, 0.0, 0.0],
            [0.0, c, -s],
            [0.0, s, c],
        ],
        dtype=np.float32,
    )


def rotation_y(rad: float) -> np.ndarray:
    c, s = math.cos(rad), math.sin(rad)
    return np.array(
        [
            [c, 0.0, s],
            [0.0, 1.0, 0.0],
            [-s, 0.0, c],
        ],
        dtype=np.float32,
    )


def rotation_z(rad: float) -> np.ndarray:
    c, s = math.cos(rad), math.sin(rad)
    return np.array(
        [
            [c, -s, 0.0],
            [s, c, 0.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float32,
    )


def compose_pose_4x4(x: float, y: float, z: float, heading_deg: float, roll_deg: float = 0.0, pitch_deg: float = 0.0) -> np.ndarray:
    T = np.eye(4, dtype=np.float32)
    R = rotation_z(math.radians(heading_deg)) @ rotation_y(math.radians(pitch_deg)) @ rotation_x(math.radians(roll_deg))
    T[:3, :3] = R
    T[:3, 3] = np.array([x, y, z], dtype=np.float32)
    return T


@dataclass
class CameraIntrinsics:
    width: int
    height: int
    fx: float
    fy: float
    cx: float
    cy: float

    @classmethod
    def from_hfov(cls, width: int, height: int, hfov_deg: float) -> "CameraIntrinsics":
        hfov_rad = math.radians(max(10.0, min(160.0, hfov_deg)))
        fx = (width * 0.5) / math.tan(hfov_rad * 0.5)
        fy = fx
        return cls(
            width=width,
            height=height,
            fx=float(fx),
            fy=float(fy),
            cx=float(width * 0.5),
            cy=float(height * 0.5),
        )


_OPT_TO_BODY = np.array(
    [
        [0.0, 0.0, 1.0],
        [-1.0, 0.0, 0.0],
        [0.0, -1.0, 0.0],
    ],
    dtype=np.float32,
)


class CameraModel:
    def __init__(
        self,
        hfov_deg: float = 65.0,
        camera_height_m: float = 0.12,
        camera_pitch_deg: float = 10.0,
        min_range_m: float = 0.18,
        max_range_m: float = 5.0,
        ransac_floor_align: bool = True
    ) -> None:
        self.hfov_deg = float(hfov_deg)
        self.base_height_m = float(camera_height_m)
        self.base_pitch_deg = float(camera_pitch_deg)
        self.min_range_m = float(min_range_m)
        self.max_range_m = float(max_range_m)
        self.ransac_floor_align = bool(ransac_floor_align)

        self._intrinsics_cache: dict[tuple[int, int], CameraIntrinsics] = {}
        self._uv_cache: dict[tuple[int, int, int], tuple[np.ndarray, np.ndarray]] = {}

        # smoothed RANSAC floor alignment offsets
        self._pitch_corr_rad: float = 0.0
        self._roll_corr_rad: float = 0.0
        self._height_corr_m: float = 0.0
        self._rng = np.random.default_rng(42)

    def intrinsics_for(self, width: int, height: int) -> CameraIntrinsics:
        key = (width, height)
        intr = self._intrinsics_cache.get(key)
        if intr is None:
            intr = CameraIntrinsics.from_hfov(width, height, self.hfov_deg)
            self._intrinsics_cache[key] = intr
        return intr

    def cam_to_body_matrix(self) -> np.ndarray:
        pitch_rad = math.radians(self.base_pitch_deg) + self._pitch_corr_rad
        roll_rad = self._roll_corr_rad
        R = rotation_y(pitch_rad) @ rotation_x(roll_rad) @ _OPT_TO_BODY
        T = np.eye(4, dtype=np.float32)
        T[:3, :3] = R
        T[:3, 3] = np.array([0.0, 0.0, self.base_height_m + self._height_corr_m], dtype=np.float32)
        return T

    def _get_uv_grid(self, width: int, height: int, stride: int) -> tuple[np.ndarray, np.ndarray]:
        key = (width, height, stride)
        grid = self._uv_cache.get(key)
        if grid is None:
            us = np.arange(0, width, stride, dtype=np.float32)
            vs = np.arange(0, height, stride, dtype=np.float32)
            uu, vv = np.meshgrid(us, vs)
            grid = (uu, vv)
            self._uv_cache[key] = grid
        return grid

    def depth_to_body_points(
        self,
        depth_m: np.ndarray,
        bgr_frame: np.ndarray | None = None,
        stride: int = 4,
        update_floor_align: bool = True
    ) -> tuple[np.ndarray, np.ndarray]:
        h, w = depth_m.shape[:2]
        intr = self.intrinsics_for(w, h)
        uu, vv = self._get_uv_grid(w, h, stride)

        d_sub = depth_m[::stride, ::stride].astype(np.float32, copy=False)
        valid = np.isfinite(d_sub) & (d_sub >= self.min_range_m) & (d_sub <= self.max_range_m)
        if not np.any(valid):
            return np.empty((0, 3), dtype=np.float32), np.empty((0, 3), dtype=np.uint8)

        z_c = d_sub[valid]
        x_c = (uu[valid] - intr.cx) * z_c / intr.fx
        y_c = (vv[valid] - intr.cy) * z_c / intr.fy
        pts_cam = np.stack((x_c, y_c, z_c), axis=-1)  # (N, 3)

        if bgr_frame is not None and bgr_frame.shape[:2] == (h, w):
            bgr_sub = bgr_frame[::stride, ::stride][valid]
            colors_rgb = bgr_sub[:, ::-1].astype(np.uint8, copy=False)
        else:
            colors_rgb = np.full((pts_cam.shape[0], 3), 180, dtype=np.uint8)

        T_cb = self.cam_to_body_matrix()
        pts_body = pts_cam @ T_cb[:3, :3].T + T_cb[:3, 3]

        if update_floor_align and self.ransac_floor_align and pts_body.shape[0] >= 80:
            if self._update_ransac_floor_alignment(pts_body):
                T_cb = self.cam_to_body_matrix()
                pts_body = pts_cam @ T_cb[:3, :3].T + T_cb[:3, 3]

        return pts_body.astype(np.float32, copy=False), colors_rgb

    @staticmethod
    def body_to_world_points(pts_body: np.ndarray, body_to_world_4x4: np.ndarray) -> np.ndarray:
        if pts_body.shape[0] == 0:
            return pts_body
        return (pts_body @ body_to_world_4x4[:3, :3].T + body_to_world_4x4[:3, 3]).astype(np.float32, copy=False)

    def project_world_to_pixel(
        self,
        pts_world: np.ndarray,
        world_to_cam_4x4: np.ndarray,
        intrinsics: CameraIntrinsics
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        if pts_world.shape[0] == 0:
            empty_i = np.empty((0,), dtype=np.int32)
            empty_f = np.empty((0,), dtype=np.float32)
            empty_b = np.empty((0,), dtype=bool)
            return empty_i, empty_i, empty_f, empty_b

        pts_cam = pts_world @ world_to_cam_4x4[:3, :3].T + world_to_cam_4x4[:3, 3]
        z_c = pts_cam[:, 2]
        in_front = (z_c >= self.min_range_m) & (z_c <= self.max_range_m)
        safe_z = np.where(z_c > 1e-4, z_c, 1.0)
        u = np.round(pts_cam[:, 0] * intrinsics.fx / safe_z + intrinsics.cx).astype(np.int32)
        v = np.round(pts_cam[:, 1] * intrinsics.fy / safe_z + intrinsics.cy).astype(np.int32)
        in_bounds = in_front & (u >= 0) & (u < intrinsics.width) & (v >= 0) & (v < intrinsics.height)
        return u, v, z_c.astype(np.float32, copy=False), in_bounds

    def _update_ransac_floor_alignment(self, pts_body: np.ndarray) -> bool:
        cand_mask = (
            (pts_body[:, 0] >= 0.25)
            & (pts_body[:, 0] <= 2.5)
            & (pts_body[:, 2] >= -0.18)
            & (pts_body[:, 2] <= 0.08)
        )
        cands = pts_body[cand_mask]
        if cands.shape[0] < 60:
            return False

        n_pts = cands.shape[0]
        best_inliers = None
        best_count = 0
        thresh = 0.02

        for _ in range(32):
            idx = self._rng.choice(n_pts, size=3, replace=False)
            p0, p1, p2 = cands[idx[0]], cands[idx[1]], cands[idx[2]]
            normal = np.cross(p1 - p0, p2 - p0)
            norm = float(np.linalg.norm(normal))
            if norm < 1e-5:
                continue
            normal /= norm
            if normal[2] < 0.0:
                normal = -normal
            # ignore steep surfaces/ramps
            if normal[2] < 0.985:
                continue
            d = -float(np.dot(normal, p0))
            dist = np.abs(cands @ normal + d)
            inliers = dist < thresh
            count = int(np.count_nonzero(inliers))
            if count > best_count:
                best_count = count
                best_inliers = inliers

        if best_inliers is None or best_count < max(45, int(0.35 * n_pts)):
            return False

        floor_pts = cands[best_inliers]
        centroid = floor_pts.mean(axis=0)
        centered = floor_pts - centroid
        _, _, vh = np.linalg.svd(centered, full_matrices=False)
        normal = vh[-1]
        if normal[2] < 0.0:
            normal = -normal
        if normal[2] < 0.985:
            return False

        res_pitch = -math.atan2(float(normal[0]), float(normal[2]))
        res_roll = math.atan2(float(normal[1]), float(normal[2]))
        res_height = -float(centroid[2])

        max_rad = math.radians(8.0)
        alpha = 0.08
        self._pitch_corr_rad = float(np.clip(self._pitch_corr_rad + alpha * res_pitch, -max_rad, max_rad))
        self._roll_corr_rad = float(np.clip(self._roll_corr_rad + alpha * res_roll, -max_rad, max_rad))
        self._height_corr_m = float(np.clip(self._height_corr_m + alpha * res_height, -0.05, 0.05))
        return True

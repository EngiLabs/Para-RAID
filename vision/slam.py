from __future__ import annotations

import logging
import struct
import time
from dataclasses import dataclass

import numpy as np

from vision.camera_model import CameraIntrinsics, CameraModel
from vision.traversability import TraversabilityGrid

logger = logging.getLogger(__name__)

_VOXEL_OFFSET = 1 << 19
_VOXEL_MASK = (1 << 20) - 1


def _pack_voxel_keys(ix: np.ndarray, iy: np.ndarray, iz: np.ndarray) -> np.ndarray:
    px = (ix.astype(np.int64) + _VOXEL_OFFSET) & _VOXEL_MASK
    py = (iy.astype(np.int64) + _VOXEL_OFFSET) & _VOXEL_MASK
    pz = (iz.astype(np.int64) + _VOXEL_OFFSET) & _VOXEL_MASK
    return (px << 40) | (py << 20) | pz


@dataclass
class MapPoint:
    x: float
    y: float
    z: float
    r: int = 180
    g: int = 180
    b: int = 180
    label: int = 0


@dataclass
class MapUpdateStats:
    total_points: int
    added_points: int
    cleared_frustum: int
    pruned_ttl: int


class PointCloudMap:
    """3D point cloud with per-frame frustum clearing and TTL/LRU pruning"""

    def __init__(self, voxel_size_m: float = 0.04, max_points: int = 30000, point_ttl_s: float = 15.0, frustum_margin_m: float = 0.08) -> None:
        self.voxel_size_m = float(voxel_size_m)
        self.max_points = int(max_points)
        self.point_ttl_s = float(point_ttl_s)
        self.frustum_margin_m = float(frustum_margin_m)

        self._keys = np.empty((0,), dtype=np.int64)
        self._xyz = np.empty((0, 3), dtype=np.float32)
        self._rgb = np.empty((0, 3), dtype=np.uint8)
        self._labels = np.empty((0,), dtype=np.uint8)
        self._timestamps = np.empty((0,), dtype=np.float64)
        self._version: int = 0

    @property
    def version(self) -> int:
        return self._version

    @property
    def point_count(self) -> int:
        return int(self._keys.shape[0])

    def clear(self) -> None:
        self._keys = np.empty((0,), dtype=np.int64)
        self._xyz = np.empty((0, 3), dtype=np.float32)
        self._rgb = np.empty((0, 3), dtype=np.uint8)
        self._labels = np.empty((0,), dtype=np.uint8)
        self._timestamps = np.empty((0,), dtype=np.float64)
        self._version += 1

    def update(
        self,
        pts_world: np.ndarray,
        colors_rgb: np.ndarray,
        camera_model: CameraModel,
        world_to_cam_4x4: np.ndarray,
        intrinsics: CameraIntrinsics,
        depth_m: np.ndarray,
        traversability: TraversabilityGrid | None = None,
        robot_z: float = 0.0,
        now_ts: float | None = None
    ) -> MapUpdateStats:
        ts = time.monotonic() if now_ts is None else float(now_ts)
        cleared_frustum = 0
        pruned_ttl = 0

        # 1  remove stale voxels (TTL) and voxels invalidated in the current camera frustum
        if self._keys.shape[0] > 0:
            keep = (ts - self._timestamps) <= self.point_ttl_s
            pruned_ttl = int(np.count_nonzero(~keep))

            if np.any(keep):
                u, v, z_vox, in_bounds = camera_model.project_world_to_pixel(
                    self._xyz, world_to_cam_4x4, intrinsics
                )
                check = keep & in_bounds
                if np.any(check):
                    measured = depth_m[v[check], u[check]]
                    valid_m = np.isfinite(measured) & (measured >= camera_model.min_range_m)
                    # clear voxels that lie clearly in front of the new observed surface (dynamic object moved away)
                    # or right on the re-observed surface so fresh measurements replace old ones cleanly
                    is_empty_in_front = valid_m & (z_vox[check] < (measured - self.frustum_margin_m))
                    check_indices = np.flatnonzero(check)
                    cleared_indices = check_indices[is_empty_in_front]
                    if cleared_indices.size > 0:
                        keep[cleared_indices] = False
                        cleared_frustum = int(cleared_indices.size)

            if not np.all(keep):
                self._keys = self._keys[keep]
                self._xyz = self._xyz[keep]
                self._rgb = self._rgb[keep]
                self._labels = self._labels[keep]
                self._timestamps = self._timestamps[keep]

        # 2  update persistent 2.5D traversability grid with raw frame points
        if traversability is not None and pts_world.shape[0] > 0:
            traversability.update_from_points(pts_world, robot_z=robot_z)

        # 3  quantize incoming frame points to voxel grid and average per-voxel duplicates
        added_points = 0
        if pts_world.shape[0] > 0:
            inv_v = 1.0 / self.voxel_size_m
            ix = np.floor(pts_world[:, 0] * inv_v).astype(np.int32)
            iy = np.floor(pts_world[:, 1] * inv_v).astype(np.int32)
            iz = np.floor(pts_world[:, 2] * inv_v).astype(np.int32)
            new_keys = _pack_voxel_keys(ix, iy, iz)

            order = np.argsort(new_keys)
            keys_s = new_keys[order]
            xyz_s = pts_world[order]
            rgb_s = colors_rgb[order].astype(np.float32)

            uniq_keys, start_idx, counts = np.unique(keys_s, return_index=True, return_counts=True)
            inv_counts = (1.0 / counts).astype(np.float32)[:, None]
            uniq_xyz = np.add.reduceat(xyz_s, start_idx, axis=0) * inv_counts
            uniq_rgb = np.clip(np.add.reduceat(rgb_s, start_idx, axis=0) * inv_counts, 0, 255).astype(np.uint8)
            uniq_ts = np.full((uniq_keys.shape[0],), ts, dtype=np.float64)

            if self._keys.shape[0] == 0:
                self._keys = uniq_keys
                self._xyz = uniq_xyz.astype(np.float32)
                self._rgb = uniq_rgb
                self._timestamps = uniq_ts
                self._labels = np.zeros((uniq_keys.shape[0],), dtype=np.uint8)
                added_points = int(uniq_keys.shape[0])
            else:
                # merge sorted self._keys with sorted uniq_keys
                pos = np.searchsorted(self._keys, uniq_keys)
                in_range = pos < self._keys.shape[0]
                matched = np.zeros((uniq_keys.shape[0],), dtype=bool)
                matched[in_range] = self._keys[pos[in_range]] == uniq_keys[in_range]

                if np.any(matched):
                    m_pos = pos[matched]
                    alpha = 0.5
                    self._xyz[m_pos] = (1.0 - alpha) * self._xyz[m_pos] + alpha * uniq_xyz[matched]
                    self._rgb[m_pos] = np.clip(
                        (1.0 - alpha) * self._rgb[m_pos].astype(np.float32) + alpha * uniq_rgb[matched].astype(np.float32),
                        0,
                        255,
                    ).astype(np.uint8)
                    self._timestamps[m_pos] = ts

                unmatched = ~matched
                if np.any(unmatched):
                    added_points = int(np.count_nonzero(unmatched))
                    all_keys = np.concatenate((self._keys, uniq_keys[unmatched]))
                    all_xyz = np.concatenate((self._xyz, uniq_xyz[unmatched].astype(np.float32)), axis=0)
                    all_rgb = np.concatenate((self._rgb, uniq_rgb[unmatched]), axis=0)
                    all_ts = np.concatenate((self._timestamps, uniq_ts[unmatched]))
                    all_lbl = np.concatenate(
                        (self._labels, np.zeros((added_points,), dtype=np.uint8))
                    )
                    sort_idx = np.argsort(all_keys)
                    self._keys = all_keys[sort_idx]
                    self._xyz = all_xyz[sort_idx]
                    self._rgb = all_rgb[sort_idx]
                    self._timestamps = all_ts[sort_idx]
                    self._labels = all_lbl[sort_idx]

        # 4  enforce max_points LRU cap (keep newest points)
        if self._keys.shape[0] > self.max_points:
            newest = np.argpartition(self._timestamps, -self.max_points)[-self.max_points :]
            # preserve sorted key order for fast binary search on next frame
            newest.sort()
            self._keys = self._keys[newest]
            self._xyz = self._xyz[newest]
            self._rgb = self._rgb[newest]
            self._timestamps = self._timestamps[newest]
            self._labels = self._labels[newest]

        # 5  refresh semantic traversability labels (0=floor, 1=ramp, 2=obstacle)
        if traversability is not None and self._xyz.shape[0] > 0:
            self._labels = traversability.classify_points(self._xyz)

        self._version += 1
        return MapUpdateStats(
            total_points=int(self._keys.shape[0]),
            added_points=added_points,
            cleared_frustum=cleared_frustum,
            pruned_ttl=pruned_ttl,
        )

    def get_arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        return self._xyz.copy(), self._rgb.copy(), self._labels.copy()

    def pack_binary(self) -> bytes:
        n = int(self._xyz.shape[0])
        header = struct.pack("<I", n)
        if n == 0:
            return header
        xyz_bytes = np.ascontiguousarray(self._xyz, dtype="<f4").tobytes()
        rgb_bytes = np.ascontiguousarray(self._rgb, dtype=np.uint8).tobytes()
        lbl_bytes = np.ascontiguousarray(self._labels, dtype=np.uint8).tobytes()
        return header + xyz_bytes + rgb_bytes + lbl_bytes

    def get_map_as_dict(self, max_items: int = 5000) -> list[dict[str, float | int]]:
        n = self._xyz.shape[0]
        if n == 0:
            return []
        step = max(1, n // max_items)
        xyz = self._xyz[::step]
        rgb = self._rgb[::step]
        lbl = self._labels[::step]
        return [
            {
                "x": round(float(xyz[i, 0]), 3),
                "y": round(float(xyz[i, 1]), 3),
                "z": round(float(xyz[i, 2]), 3),
                "r": int(rgb[i, 0]),
                "g": int(rgb[i, 1]),
                "b": int(rgb[i, 2]),
                "label": int(lbl[i]),
            }
            for i in range(xyz.shape[0])
        ]


MonocularSLAM = PointCloudMap

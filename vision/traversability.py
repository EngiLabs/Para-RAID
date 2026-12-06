from __future__ import annotations

import math
from enum import IntEnum

import cv2
import numpy as np


class CellState(IntEnum):
    UNKNOWN = 0
    FREE = 1
    RAMP = 2
    OBSTACLE = 3


class TraversabilityGrid:
    """Persistent global 2.5D elevation and traversability costmap."""

    def __init__(
        self,
        cell_size_m: float = 0.05,
        grid_size_m: float = 12.0,
        robot_radius_m: float = 0.18,
        climb_max_slope_deg: float = 20.0,
        climb_max_step_m: float = 0.025,
        obstacle_min_height_m: float = 0.04,
        robot_clearance_height_m: float = 0.24
    ) -> None:
        self.cell_size_m = float(cell_size_m)
        self.grid_size_m = float(grid_size_m)
        self.robot_radius_m = float(robot_radius_m)
        self.climb_max_slope_deg = float(climb_max_slope_deg)
        self.climb_max_step_m = float(climb_max_step_m)
        self.obstacle_min_height_m = float(obstacle_min_height_m)
        self.robot_clearance_height_m = float(robot_clearance_height_m)

        self.cells_per_side = max(20, int(round(self.grid_size_m / self.cell_size_m)))
        self.origin_x = -0.5 * self.cells_per_side * self.cell_size_m
        self.origin_y = -0.5 * self.cells_per_side * self.cell_size_m

        shape = (self.cells_per_side, self.cells_per_side)  # [gy, gx]
        self.floor_z = np.full(shape, np.nan, dtype=np.float32)
        self.max_z = np.full(shape, np.nan, dtype=np.float32)
        self.slope_deg = np.zeros(shape, dtype=np.float32)
        self.state = np.full(shape, CellState.UNKNOWN, dtype=np.uint8)
        self.cost = np.full(shape, 2.0, dtype=np.float32)  # moderate cost for unknown frontier
        self.obs_count = np.zeros(shape, dtype=np.uint16)
        self.obstacle_hits = np.zeros(shape, dtype=np.float32)  # log-odds-like confidence [0..5]
        self._dirty = True
        self._cached_costmap: np.ndarray | None = None

    def reset(self) -> None:
        self.floor_z.fill(np.nan)
        self.max_z.fill(np.nan)
        self.slope_deg.fill(0.0)
        self.state.fill(CellState.UNKNOWN)
        self.cost.fill(2.0)
        self.obs_count.fill(0)
        self.obstacle_hits.fill(0.0)
        self._dirty = True
        self._cached_costmap = None

    def world_to_grid(self, x: float, y: float) -> tuple[int, int]:
        gx = int(math.floor((x - self.origin_x) / self.cell_size_m))
        gy = int(math.floor((y - self.origin_y) / self.cell_size_m))
        return gx, gy

    def grid_to_world(self, gx: int, gy: int) -> tuple[float, float]:
        x = self.origin_x + (gx + 0.5) * self.cell_size_m
        y = self.origin_y + (gy + 0.5) * self.cell_size_m
        return x, y

    def in_bounds(self, gx: int, gy: int) -> bool:
        return 0 <= gx < self.cells_per_side and 0 <= gy < self.cells_per_side

    def update_from_points(self, pts_world: np.ndarray, robot_z: float = 0.0) -> None:
        """3D points (N, 3) -> 2.5D elevation & cost grid"""
        if pts_world.shape[0] == 0:
            return

        # filter out ceiling / high overhang points far above the robot
        max_relevant_z = robot_z + self.robot_clearance_height_m + 0.35
        min_relevant_z = robot_z - 0.50
        z_mask = (pts_world[:, 2] >= min_relevant_z) & (pts_world[:, 2] <= max_relevant_z)
        pts = pts_world[z_mask]
        if pts.shape[0] == 0:
            return

        gx = np.floor((pts[:, 0] - self.origin_x) / self.cell_size_m).astype(np.int32)
        gy = np.floor((pts[:, 1] - self.origin_y) / self.cell_size_m).astype(np.int32)
        in_b = (gx >= 0) & (gx < self.cells_per_side) & (gy >= 0) & (gy < self.cells_per_side)
        if not np.any(in_b):
            return

        gx = gx[in_b]
        gy = gy[in_b]
        zs = pts[in_b, 2].astype(np.float32, copy=False)

        flat_idx = gy * self.cells_per_side + gx
        order = np.argsort(flat_idx)
        flat_sorted = flat_idx[order]
        z_sorted = zs[order]

        uniq_cells, start_idx = np.unique(flat_sorted, return_index=True)
        cell_min_z = np.minimum.reduceat(z_sorted, start_idx)
        cell_max_z = np.maximum.reduceat(z_sorted, start_idx)

        uy = uniq_cells // self.cells_per_side
        ux = uniq_cells % self.cells_per_side

        # update floor_z and max_z with EMA
        existing_floor = self.floor_z[uy, ux]
        is_new = np.isnan(existing_floor)
        alpha = 0.45

        updated_floor = np.where(is_new, cell_min_z, (1.0 - alpha) * existing_floor + alpha * cell_min_z)
        # keep max_z within robot clearance band above floor_z
        clamped_max = np.minimum(cell_max_z, updated_floor + self.robot_clearance_height_m + 0.10)
        existing_max = self.max_z[uy, ux]
        updated_max = np.where(is_new, clamped_max, (1.0 - alpha) * existing_max + alpha * clamped_max)

        self.floor_z[uy, ux] = updated_floor
        self.max_z[uy, ux] = updated_max
        self.obs_count[uy, ux] = np.minimum(self.obs_count[uy, ux].astype(np.int32) + 1, 65000).astype(np.uint16)

        # vertical obstacle evidence within each observed cell
        span = cell_max_z - cell_min_z
        has_vertical_obstacle = (span > self.obstacle_min_height_m) & (
            cell_max_z <= updated_floor + self.robot_clearance_height_m + 0.15
        )
        hits = self.obstacle_hits[uy, ux]
        hits = np.where(has_vertical_obstacle, np.minimum(hits + 1.5, 5.0), np.maximum(hits - 0.6, 0.0))
        self.obstacle_hits[uy, ux] = hits

        self._recompute_classification_region(
            int(uy.min()),
            int(uy.max()),
            int(ux.min()),
            int(ux.max()),
        )
        self._dirty = True

    def _recompute_classification_region(self, y0: int, y1: int, x0: int, x1: int) -> None:
        # expand bounding box by 1 cell so neighbor slopes update consistently
        ry0 = max(0, y0 - 1)
        ry1 = min(self.cells_per_side - 1, y1 + 1)
        rx0 = max(0, x0 - 1)
        rx1 = min(self.cells_per_side - 1, x1 + 1)

        pad_y0 = max(0, ry0 - 1)
        pad_y1 = min(self.cells_per_side, ry1 + 2)
        pad_x0 = max(0, rx0 - 1)
        pad_x1 = min(self.cells_per_side, rx1 + 2)

        sub_z = self.floor_z[pad_y0:pad_y1, pad_x0:pad_x1]
        valid = ~np.isnan(sub_z)
        if not np.any(valid):
            return

        # fill NaN temporarily with local center values for clean finite differences
        # compute 4-neighbor height differences and local slope
        sh, sw = sub_z.shape
        max_step_allowed = max(
            self.climb_max_step_m,
            math.tan(math.radians(self.climb_max_slope_deg)) * self.cell_size_m * 1.35,
        )

        # compute central/one-sided gradients in X and Y
        dz_dx = np.zeros_like(sub_z, dtype=np.float32)
        dz_dy = np.zeros_like(sub_z, dtype=np.float32)
        max_dz = np.zeros_like(sub_z, dtype=np.float32)

        # left/right differences
        if sw >= 2:
            diff_r = np.abs(sub_z[:, 1:] - sub_z[:, :-1])
            both_lr = valid[:, 1:] & valid[:, :-1]
            diff_r = np.where(both_lr, diff_r, 0.0)
            max_dz[:, :-1] = np.maximum(max_dz[:, :-1], diff_r)
            max_dz[:, 1:] = np.maximum(max_dz[:, 1:], diff_r)

            signed_lr = np.where(both_lr, (sub_z[:, 1:] - sub_z[:, :-1]) / self.cell_size_m, 0.0)
            dz_dx[:, :-1] = np.where(both_lr, signed_lr, dz_dx[:, :-1])
            dz_dx[:, 1:] = np.where(both_lr, signed_lr, dz_dx[:, 1:])
        # up/down differences
        if sh >= 2:
            diff_d = np.abs(sub_z[1:, :] - sub_z[:-1, :])
            both_ud = valid[1:, :] & valid[:-1, :]
            diff_d = np.where(both_ud, diff_d, 0.0)
            max_dz[:-1, :] = np.maximum(max_dz[:-1, :], diff_d)
            max_dz[1:, :] = np.maximum(max_dz[1:, :], diff_d)

            signed_ud = np.where(both_ud, (sub_z[1:, :] - sub_z[:-1, :]) / self.cell_size_m, 0.0)
            dz_dy[:-1, :] = np.where(both_ud, signed_ud, dz_dy[:-1, :])
            dz_dy[1:, :] = np.where(both_ud, signed_ud, dz_dy[1:, :])

        grad = np.hypot(dz_dx, dz_dy)
        slope = np.degrees(np.arctan(grad)).astype(np.float32)

        sy0 = ry0 - pad_y0
        sy1 = ry1 - pad_y0 + 1
        sx0 = rx0 - pad_x0
        sx1 = rx1 - pad_x0 + 1

        reg_valid = valid[sy0:sy1, sx0:sx1]
        reg_slope = slope[sy0:sy1, sx0:sx1]
        reg_max_dz = max_dz[sy0:sy1, sx0:sx1]
        reg_hits = self.obstacle_hits[ry0 : ry1 + 1, rx0 : rx1 + 1]

        is_obstacle = reg_valid & (
            (reg_hits >= 1.2)
            | (reg_slope > self.climb_max_slope_deg)
            | (reg_max_dz > max_step_allowed)
        )
        is_ramp = reg_valid & (~is_obstacle) & (reg_slope > 6.0)
        is_free = reg_valid & (~is_obstacle) & (~is_ramp)

        reg_state = np.full(reg_valid.shape, CellState.UNKNOWN, dtype=np.uint8)
        reg_state[is_free] = CellState.FREE
        reg_state[is_ramp] = CellState.RAMP
        reg_state[is_obstacle] = CellState.OBSTACLE

        # cost: FREE=1.0, UNKNOWN=2.0, RAMP=2.5..8.5, OBSTACLE=inf
        reg_cost = np.full(reg_valid.shape, 2.0, dtype=np.float32)
        reg_cost[is_free] = 1.0
        ramp_ratio = np.clip(reg_slope / max(self.climb_max_slope_deg, 1.0), 0.0, 1.0)
        reg_cost[is_ramp] = 2.5 + 6.0 * ramp_ratio[is_ramp]
        reg_cost[is_obstacle] = np.inf

        self.slope_deg[ry0 : ry1 + 1, rx0 : rx1 + 1] = np.where(reg_valid, reg_slope, 0.0)
        self.state[ry0 : ry1 + 1, rx0 : rx1 + 1] = reg_state
        self.cost[ry0 : ry1 + 1, rx0 : rx1 + 1] = reg_cost

    def get_planning_costmap(self) -> np.ndarray:
        if not self._dirty and self._cached_costmap is not None:
            return self._cached_costmap

        costmap = self.cost.copy()
        obs_mask = (self.state == CellState.OBSTACLE).astype(np.uint8)
        if np.any(obs_mask):
            inflate_cells = max(1, int(math.ceil(self.robot_radius_m / self.cell_size_m)))
            ksize = 2 * inflate_cells + 1
            kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
            lethal_inflated = cv2.dilate(obs_mask, kernel)
            costmap[lethal_inflated > 0] = np.inf

            # soft safety halo (2 extra cells beyond robot radius)
            free_for_dt = (1 - lethal_inflated).astype(np.uint8)
            dist_cells = cv2.distanceTransform(free_for_dt, cv2.DIST_L2, 3)
            halo_cells = 3.0
            halo_mask = (lethal_inflated == 0) & (dist_cells > 0) & (dist_cells <= halo_cells)
            if np.any(halo_mask):
                penalty = 3.5 * (1.0 - dist_cells[halo_mask] / halo_cells)
                costmap[halo_mask] += penalty

        self._cached_costmap = costmap
        self._dirty = False
        return costmap

    def classify_points(self, pts_world: np.ndarray) -> np.ndarray:  # 0=floor, 1=ramp, 2=obstacle
        if pts_world.shape[0] == 0:
            return np.empty((0,), dtype=np.uint8)

        labels = np.zeros((pts_world.shape[0],), dtype=np.uint8)
        gx = np.floor((pts_world[:, 0] - self.origin_x) / self.cell_size_m).astype(np.int32)
        gy = np.floor((pts_world[:, 1] - self.origin_y) / self.cell_size_m).astype(np.int32)
        in_b = (gx >= 0) & (gx < self.cells_per_side) & (gy >= 0) & (gy < self.cells_per_side)
        if not np.any(in_b):
            return labels

        st = self.state[gy[in_b], gx[in_b]]
        fz = self.floor_z[gy[in_b], gx[in_b]]
        pz = pts_world[in_b, 2]

        pts_lbl = np.zeros_like(st, dtype=np.uint8)
        pts_lbl[st == CellState.RAMP] = 1
        pts_lbl[st == CellState.OBSTACLE] = 2
        above_floor = (~np.isnan(fz)) & ((pz - fz) > self.obstacle_min_height_m)
        pts_lbl[above_floor] = 2

        labels[in_b] = pts_lbl
        return labels

    def is_cell_ramp(self, x: float, y: float) -> bool:
        gx, gy = self.world_to_grid(x, y)
        if not self.in_bounds(gx, gy):
            return False
        return bool(self.state[gy, gx] == CellState.RAMP)

    def is_point_blocked(self, x: float, y: float) -> bool:
        gx, gy = self.world_to_grid(x, y)
        if not self.in_bounds(gx, gy):
            return False
        cm = self.get_planning_costmap()
        return bool(not np.isfinite(cm[gy, gx]))

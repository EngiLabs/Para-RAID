from __future__ import annotations

import heapq
import logging
import math
from collections import deque
from dataclasses import dataclass

import numpy as np

from vision.traversability import CellState, TraversabilityGrid

logger = logging.getLogger(__name__)


@dataclass
class Waypoint:
    x: float
    y: float
    on_ramp: bool = False

    def to_dict(self) -> dict[str, float | bool]:
        return {
            "x": round(self.x, 3),
            "y": round(self.y, 3),
            "on_ramp": self.on_ramp,
        }


@dataclass
class PlanResult:
    waypoints: list[Waypoint]
    found: bool
    total_cost: float = 0.0


# 8-connected neighbors: (dx, dy, step_len)
_NEIGHBORS: tuple[tuple[int, int, float], ...] = (
    (1, 0, 1.0),
    (-1, 0, 1.0),
    (0, 1, 1.0),
    (0, -1, 1.0),
    (1, 1, math.sqrt(2.0)),
    (1, -1, math.sqrt(2.0)),
    (-1, 1, math.sqrt(2.0)),
    (-1, -1, math.sqrt(2.0)),
)


def _octile_heuristic(x0: int, y0: int, x1: int, y1: int) -> float:
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    return float(max(dx, dy) + (math.sqrt(2.0) - 1.0) * min(dx, dy))


def _bresenham_cells(x0: int, y0: int, x1: int, y1: int) -> list[tuple[int, int]]:
    cells: list[tuple[int, int]] = []
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    x, y = x0, y0
    while True:
        cells.append((x, y))
        if x == x1 and y == y1:
            break
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            x += sx
        if e2 < dx:
            err += dx
            y += sy
    return cells


class Navigator:
    """A* + line-of-sight smoothing planner"""

    def __init__(self) -> None:
        self._path: list[Waypoint] = []

    def _find_nearest_free(self, costmap: np.ndarray, sx: int, sy: int, max_radius: int) -> tuple[int, int] | None:
        h, w = costmap.shape
        if 0 <= sx < w and 0 <= sy < h and np.isfinite(costmap[sy, sx]):
            return sx, sy

        visited = {(sx, sy)}
        q: deque[tuple[int, int, int]] = deque([(sx, sy, 0)])
        while q:
            cx, cy, dist = q.popleft()
            if dist >= max_radius:
                continue
            for dx, dy, _ in _NEIGHBORS:
                nx, ny = cx + dx, cy + dy
                if (nx, ny) in visited:
                    continue
                visited.add((nx, ny))
                if 0 <= nx < w and 0 <= ny < h:
                    if np.isfinite(costmap[ny, nx]):
                        return nx, ny
                    q.append((nx, ny, dist + 1))
        return None

    def plan_path_sync(self, start_x: float, start_y: float, goal_x: float, goal_y: float, grid: TraversabilityGrid | None = None) -> PlanResult:
        if grid is None:
            wps = [Waypoint(start_x, start_y), Waypoint(goal_x, goal_y)]
            self._path = wps
            return PlanResult(waypoints=wps, found=True, total_cost=math.hypot(goal_x - start_x, goal_y - start_y))

        costmap = grid.get_planning_costmap()
        h, w = costmap.shape

        sx, sy = grid.world_to_grid(start_x, start_y)
        gx, gy = grid.world_to_grid(goal_x, goal_y)

        # clamp start/goal into grid bounds
        sx = max(0, min(w - 1, sx))
        sy = max(0, min(h - 1, sy))
        gx = max(0, min(w - 1, gx))
        gy = max(0, min(h - 1, gy))

        # allow escaping if robot sits inside an inflated obstacle border
        start_cell = self._find_nearest_free(costmap, sx, sy, max_radius=8)
        goal_cell = self._find_nearest_free(costmap, gx, gy, max_radius=5)
        if start_cell is None or goal_cell is None:
            self._path = []
            return PlanResult(waypoints=[], found=False, total_cost=math.inf)

        sx, sy = start_cell
        gx, gy = goal_cell

        if (sx, sy) == (gx, gy):
            wps = [
                Waypoint(start_x, start_y, on_ramp=grid.is_cell_ramp(start_x, start_y)),
                Waypoint(goal_x, goal_y, on_ramp=grid.is_cell_ramp(goal_x, goal_y)),
            ]
            self._path = wps
            return PlanResult(waypoints=wps, found=True, total_cost=0.0)

        # A* search
        open_heap: list[tuple[float, int, int]] = [(0.0, sx, sy)]
        g_score = np.full((h, w), np.inf, dtype=np.float32)
        g_score[sy, sx] = 0.0
        came_from: dict[tuple[int, int], tuple[int, int]] = {}
        closed = np.zeros((h, w), dtype=bool)

        found = False
        while open_heap:
            _, cx, cy = heapq.heappop(open_heap)
            if closed[cy, cx]:
                continue
            closed[cy, cx] = True

            if cx == gx and cy == gy:
                found = True
                break

            base_g = float(g_score[cy, cx])
            for dx, dy, step_len in _NEIGHBORS:
                nx, ny = cx + dx, cy + dy
                if not (0 <= nx < w and 0 <= ny < h) or closed[ny, nx]:
                    continue
                cell_cost = float(costmap[ny, nx])
                if not math.isfinite(cell_cost):
                    continue
                # prevent diagonal corner-cutting across lethal obstacles
                if dx != 0 and dy != 0:
                    if not math.isfinite(float(costmap[cy, nx])) or not math.isfinite(float(costmap[ny, cx])):
                        continue

                tentative_g = base_g + step_len * cell_cost
                if tentative_g < float(g_score[ny, nx]):
                    g_score[ny, nx] = tentative_g
                    came_from[(nx, ny)] = (cx, cy)
                    f_score = tentative_g + _octile_heuristic(nx, ny, gx, gy)
                    heapq.heappush(open_heap, (f_score, nx, ny))

        if not found:
            self._path = []
            return PlanResult(waypoints=[], found=False, total_cost=math.inf)

        # reconstruct grid cell path
        raw_cells: list[tuple[int, int]] = []
        cur = (gx, gy)
        while cur != (sx, sy):
            raw_cells.append(cur)
            cur = came_from[cur]
        raw_cells.append((sx, sy))
        raw_cells.reverse()

        # theta*-style line-of-sight path smoothing (preserving ramp boundaries & avoiding higher-cost shortcuts)
        smoothed = self._smooth_path(raw_cells, costmap, grid.state)

        waypoints: list[Waypoint] = [
            Waypoint(start_x, start_y, on_ramp=grid.is_cell_ramp(start_x, start_y))
        ]
        for cx, cy in smoothed[1:-1]:
            wx, wy = grid.grid_to_world(cx, cy)
            waypoints.append(Waypoint(wx, wy, on_ramp=bool(grid.state[cy, cx] == CellState.RAMP)))
        # final waypoint at exact requested goal (or snapped free cell if goal was blocked)
        final_x, final_y = (goal_x, goal_y) if (gx, gy) == grid.world_to_grid(goal_x, goal_y) else grid.grid_to_world(gx, gy)
        waypoints.append(Waypoint(final_x, final_y, on_ramp=grid.is_cell_ramp(final_x, final_y)))

        self._path = waypoints
        total_cost = float(g_score[gy, gx]) * grid.cell_size_m
        logger.debug("Path planned: (%.2f, %.2f) -> (%.2f, %.2f), %d waypoints", start_x, start_y, final_x, final_y, len(waypoints))
        return PlanResult(waypoints=waypoints, found=True, total_cost=total_cost)

    def _smooth_path(
        self,
        cells: list[tuple[int, int]],
        costmap: np.ndarray,
        state_grid: np.ndarray
    ) -> list[tuple[int, int]]:
        if len(cells) <= 2:
            return cells

        result: list[tuple[int, int]] = [cells[0]]
        anchor_idx = 0

        while anchor_idx < len(cells) - 1:
            ax, ay = cells[anchor_idx]
            anchor_state = int(state_grid[ay, ax])
            best_next = anchor_idx + 1

            for cand_idx in range(len(cells) - 1, anchor_idx + 1, -1):
                bx, by = cells[cand_idx]
                if self._has_line_of_sight(ax, ay, bx, by, costmap, state_grid, anchor_state):
                    best_next = cand_idx
                    break

            result.append(cells[best_next])
            anchor_idx = best_next

        return result

    @staticmethod
    def _has_line_of_sight(
        x0: int,
        y0: int,
        x1: int,
        y1: int,
        costmap: np.ndarray,
        state_grid: np.ndarray,
        anchor_state: int
    ) -> bool:
        line = _bresenham_cells(x0, y0, x1, y1)
        max_allowed = float(max(costmap[y0, x0], costmap[y1, x1])) + 0.75
        for cx, cy in line:
            c = float(costmap[cy, cx])
            if not math.isfinite(c) or c > max_allowed:
                return False
            # keep explicit waypoint transitions when entering/exiting a ramp
            if anchor_state != int(CellState.RAMP) and int(state_grid[cy, cx]) == int(CellState.RAMP):
                return False
        return True

    async def plan_path(
        self,
        start_x: float,
        start_y: float,
        goal_x: float,
        goal_y: float,
        grid: TraversabilityGrid | None = None,
    ) -> list[Waypoint]:
        return self.plan_path_sync(start_x, start_y, goal_x, goal_y, grid=grid).waypoints

    @staticmethod
    def is_path_clear(waypoints: list[Waypoint], grid: TraversabilityGrid) -> bool:
        if len(waypoints) < 2:
            return False
        costmap = grid.get_planning_costmap()
        h, w = costmap.shape
        for i in range(len(waypoints) - 1):
            x0, y0 = grid.world_to_grid(waypoints[i].x, waypoints[i].y)
            x1, y1 = grid.world_to_grid(waypoints[i + 1].x, waypoints[i + 1].y)
            x0, y0 = max(0, min(w - 1, x0)), max(0, min(h - 1, y0))
            x1, y1 = max(0, min(w - 1, x1)), max(0, min(h - 1, y1))
            for cx, cy in _bresenham_cells(x0, y0, x1, y1):
                if not math.isfinite(float(costmap[cy, cx])):
                    return False
        return True

    @staticmethod
    def distance(p1: Waypoint, p2: Waypoint) -> float:
        return math.hypot(p2.x - p1.x, p2.y - p1.y)

    @property
    def current_path(self) -> list[Waypoint]:
        return list(self._path)

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

from vision.camera_model import CameraIntrinsics, CameraModel


@dataclass
class OdometryEstimate:
    x: float
    y: float
    z: float
    heading_deg: float
    roll_deg: float
    pitch_deg: float
    slip_warning: bool = False
    vis_inliers: int = 0


def _wrap_deg(angle: float) -> float:
    return ((angle + 180.0) % 360.0) - 180.0


class HybridOdometry:
    def __init__(self, camera_model: CameraModel) -> None:
        self._camera = camera_model
        self._prev_gray: np.ndarray | None = None
        self._prev_depth: np.ndarray | None = None
        self._prev_odom: tuple[float, float, float] | None = None
        self._fused_x: float = 0.0
        self._fused_y: float = 0.0
        self._fused_z: float = 0.0
        self._fused_heading: float = 0.0
        self._stall_frames: int = 0

    def reset(self, x: float = 0.0, y: float = 0.0, heading_deg: float = 0.0, z: float = 0.0) -> None:
        self._prev_gray = None
        self._prev_depth = None
        self._prev_odom = None
        self._fused_x = float(x)
        self._fused_y = float(y)
        self._fused_z = float(z)
        self._fused_heading = _wrap_deg(float(heading_deg))
        self._stall_frames = 0

    def reanchor(self, x: float, y: float, heading_deg: float, z: float = 0.0) -> None:
        """Re-anchor VO frame history to the current frozen pose after camera recovery."""
        self.reset(x=x, y=y, heading_deg=heading_deg, z=z)

    def step(
        self,
        bgr_frame: np.ndarray,
        depth_m: np.ndarray,
        odom_x: float,
        odom_y: float,
        odom_heading_deg: float,
        imu_active: bool = False,
        imu_roll_deg: float = 0.0,
        imu_pitch_deg: float = 0.0,
        imu_yaw_deg: float = 0.0,
        robot_idle: bool = False,
    ) -> OdometryEstimate:
        gray = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2GRAY) if bgr_frame.ndim == 3 else bgr_frame

        if self._prev_gray is None or self._prev_depth is None or self._prev_odom is None:
            self._prev_gray = gray
            self._prev_depth = depth_m
            self._prev_odom = (odom_x, odom_y, odom_heading_deg)
            self._fused_x = odom_x
            self._fused_y = odom_y
            self._fused_heading = _wrap_deg(imu_yaw_deg if imu_active else odom_heading_deg)
            return OdometryEstimate(
                x=self._fused_x,
                y=self._fused_y,
                z=self._fused_z,
                heading_deg=self._fused_heading,
                roll_deg=imu_roll_deg if imu_active else 0.0,
                pitch_deg=imu_pitch_deg if imu_active else 0.0,
            )

        # delta predicted by kinematic gait odometry in world frame -> convert to body frame
        prev_ox, prev_oy, prev_oh = self._prev_odom
        dox_w = odom_x - prev_ox
        doy_w = odom_y - prev_oy
        dyaw_odom = _wrap_deg(odom_heading_deg - prev_oh)

        rad_prev = math.radians(prev_oh)
        c_p, s_p = math.cos(rad_prev), math.sin(rad_prev)
        odom_fwd = dox_w * c_p + doy_w * s_p
        odom_left = -dox_w * s_p + doy_w * c_p
        odom_step_dist = math.hypot(odom_fwd, odom_left)
        odom_moving = odom_step_dist > 0.002 or abs(dyaw_odom) > 0.2

        # When MCU telemetry explicitly reports robot is IDLE and odom_delta == 0, clamp drift to zero
        if robot_idle and not odom_moving:
            self._stall_frames = 0
            self._prev_gray = gray
            self._prev_depth = depth_m
            self._prev_odom = (odom_x, odom_y, odom_heading_deg)
            return OdometryEstimate(
                x=self._fused_x,
                y=self._fused_y,
                z=self._fused_z,
                heading_deg=self._fused_heading,
                roll_deg=imu_roll_deg if imu_active else 0.0,
                pitch_deg=imu_pitch_deg if imu_active else 0.0,
                slip_warning=False,
                vis_inliers=0,
            )

        # visual odometry delta in body frame
        h, w = depth_m.shape[:2]
        intr = self._camera.intrinsics_for(w, h)
        vis_res = self._estimate_visual_delta(self._prev_gray, gray, self._prev_depth, intr)

        slip_warning = False
        inliers = 0
        if vis_res is not None:
            vis_fwd, vis_left, vis_dyaw_deg, inliers, median_px = vis_res
            vis_step_dist = math.hypot(vis_fwd, vis_left)

            if median_px < 1.8:
                if odom_moving:
                    fwd, left, dyaw = odom_fwd * 0.5, odom_left * 0.5, dyaw_odom * 0.5
                    if odom_step_dist > 0.012 and inliers >= 15:
                        self._stall_frames += 1
                else:
                    fwd, left, dyaw = 0.0, 0.0, 0.0
                    self._stall_frames = max(0, self._stall_frames - 1)
                slip_warning = self._stall_frames >= 3
            elif vis_step_dist < 0.30 and abs(vis_dyaw_deg) < 25.0 and inliers >= 15:
                if odom_moving:
                    w_vis = 0.35 if inliers >= 25 else 0.20
                    fwd = (1.0 - w_vis) * odom_fwd + w_vis * vis_fwd
                    left = (1.0 - w_vis) * odom_left + w_vis * vis_left
                    dyaw = (1.0 - w_vis) * dyaw_odom + w_vis * vis_dyaw_deg
                    self._stall_frames = max(0, self._stall_frames - 1)
                else:
                    if median_px >= 3.5 and inliers >= 25:
                        fwd, left, dyaw = vis_fwd, vis_left, vis_dyaw_deg
                    else:
                        fwd, left, dyaw = 0.0, 0.0, 0.0
            else:
                fwd, left, dyaw = (odom_fwd, odom_left, dyaw_odom) if odom_moving else (0.0, 0.0, 0.0)
        else:
            fwd, left, dyaw = (odom_fwd, odom_left, dyaw_odom) if odom_moving else (0.0, 0.0, 0.0)

        # update fused world pose
        mid_rad = math.radians(self._fused_heading + 0.5 * dyaw)
        self._fused_x += fwd * math.cos(mid_rad) - left * math.sin(mid_rad)
        self._fused_y += fwd * math.sin(mid_rad) + left * math.cos(mid_rad)

        if imu_active:
            self._fused_heading = _wrap_deg(imu_yaw_deg)
        else:
            self._fused_heading = _wrap_deg(self._fused_heading + dyaw)

        self._prev_gray = gray
        self._prev_depth = depth_m
        self._prev_odom = (odom_x, odom_y, odom_heading_deg)

        return OdometryEstimate(
            x=self._fused_x,
            y=self._fused_y,
            z=self._fused_z,
            heading_deg=self._fused_heading,
            roll_deg=imu_roll_deg if imu_active else 0.0,
            pitch_deg=imu_pitch_deg if imu_active else 0.0,
            slip_warning=slip_warning,
            vis_inliers=inliers,
        )

    def _estimate_visual_delta(self, prev_gray: np.ndarray, cur_gray: np.ndarray, prev_depth: np.ndarray, intr: CameraIntrinsics) -> tuple[float, float, float, int, float] | None:
        if prev_gray.shape != cur_gray.shape:
            return None

        pts0 = cv2.goodFeaturesToTrack(
            prev_gray,
            maxCorners=150,
            qualityLevel=0.02,
            minDistance=12,
            blockSize=7,
        )
        if pts0 is None or len(pts0) < 12:
            return None

        pts1, status, _ = cv2.calcOpticalFlowPyrLK(
            prev_gray,
            cur_gray,
            pts0,
            None,
            winSize=(21, 21),
            maxLevel=3,
        )
        if pts1 is None or status is None:
            return None

        ok = status.ravel() == 1
        p0 = pts0[ok].reshape(-1, 2)
        p1 = pts1[ok].reshape(-1, 2)
        if p0.shape[0] < 10:
            return None

        # 2D stationary gate: if median optical flow < 1.8 px, camera did not move
        px_disp = np.linalg.norm(p1 - p0, axis=1)
        median_px = float(np.median(px_disp))
        if median_px < 1.8:
            return 0.0, 0.0, 0.0, int(p0.shape[0]), median_px

        h, w = prev_depth.shape[:2]
        u0 = np.clip(np.round(p0[:, 0]).astype(np.int32), 0, w - 1)
        v0 = np.clip(np.round(p0[:, 1]).astype(np.int32), 0, h - 1)
        d0 = prev_depth[v0, u0]

        valid = np.isfinite(d0) & (d0 >= 0.25) & (d0 <= 4.0)
        if int(np.count_nonzero(valid)) < 10:
            return None

        p0_v = p0[valid]
        p1_v = p1[valid].astype(np.float64)
        d0_v = d0[valid]
        xc = (p0_v[:, 0] - intr.cx) * d0_v / intr.fx
        yc = (p0_v[:, 1] - intr.cy) * d0_v / intr.fy
        obj_pts = np.stack((xc, yc, d0_v), axis=-1).astype(np.float64)

        K = np.array(
            [
                [intr.fx, 0.0, intr.cx],
                [0.0, intr.fy, intr.cy],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )

        success, rvec, tvec, inliers = cv2.solvePnPRansac(
            obj_pts,
            p1_v,
            K,
            None,
            iterationsCount=80,
            reprojectionError=2.5,
            confidence=0.99,
            flags=cv2.SOLVEPNP_EPNP,
        )
        if not success or inliers is None or len(inliers) < 12:
            return None

        # solvePnP gives T_{prev_cam -> cur_cam}; invert to get camera motion in prev_cam frame
        R_pc, _ = cv2.Rodrigues(rvec)
        T_pc = np.eye(4, dtype=np.float32)
        T_pc[:3, :3] = R_pc.astype(np.float32)
        T_pc[:3, 3] = tvec.ravel().astype(np.float32)

        T_cp = np.linalg.inv(T_pc).astype(np.float32)  # motion of camera in prev_cam coords
        T_cb = self._camera.cam_to_body_matrix()
        T_bc = np.linalg.inv(T_cb).astype(np.float32)
        T_body_motion = T_cb @ T_cp @ T_bc

        fwd = float(T_body_motion[0, 3])
        left = float(T_body_motion[1, 3])
        dyaw_deg = math.degrees(math.atan2(float(T_body_motion[1, 0]), float(T_body_motion[0, 0])))
        return fwd, left, dyaw_deg, int(len(inliers)), median_px

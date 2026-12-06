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
        imu_yaw_deg: float = 0.0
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

        # visual odometry delta in body frame
        h, w = depth_m.shape[:2]
        intr = self._camera.intrinsics_for(w, h)
        vis_res = self._estimate_visual_delta(self._prev_gray, gray, self._prev_depth, depth_m, intr)

        slip_warning = False
        inliers = 0
        if vis_res is not None:
            vis_fwd, vis_left, vis_dyaw_deg, inliers = vis_res
            vis_step_dist = math.hypot(vis_fwd, vis_left)

            if vis_step_dist < 0.35 and abs(vis_dyaw_deg) < 35.0:
                if odom_step_dist > 0.002 or abs(dyaw_odom) > 0.2:
                    w_vis = 0.35 if inliers >= 18 else 0.20
                    fwd = (1.0 - w_vis) * odom_fwd + w_vis * vis_fwd
                    left = (1.0 - w_vis) * odom_left + w_vis * vis_left
                    dyaw = (1.0 - w_vis) * dyaw_odom + w_vis * vis_dyaw_deg
                else:
                    if vis_step_dist > 0.015 or abs(vis_dyaw_deg) > 1.2:
                        fwd, left, dyaw = vis_fwd, vis_left, vis_dyaw_deg
                    else:
                        fwd, left, dyaw = 0.0, 0.0, 0.0

                # stall / slip detection
                if odom_step_dist > 0.012 and vis_step_dist < 0.0025 and inliers >= 15:
                    self._stall_frames += 1
                else:
                    self._stall_frames = max(0, self._stall_frames - 1)
                slip_warning = self._stall_frames >= 3
            else:
                fwd, left, dyaw = odom_fwd, odom_left, dyaw_odom
        else:
            fwd, left, dyaw = odom_fwd, odom_left, dyaw_odom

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

    def _estimate_visual_delta(self, prev_gray: np.ndarray, cur_gray: np.ndarray, prev_depth: np.ndarray, cur_depth: np.ndarray, intr: CameraIntrinsics) -> tuple[float, float, float, int] | None:
        if prev_gray.shape != cur_gray.shape:
            return None

        pts0 = cv2.goodFeaturesToTrack(
            prev_gray,
            maxCorners=120,
            qualityLevel=0.02,
            minDistance=12,
            blockSize=7,
        )
        if pts0 is None or len(pts0) < 10:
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
        if p0.shape[0] < 8:
            return None

        h, w = prev_depth.shape[:2]
        u0 = np.clip(np.round(p0[:, 0]).astype(np.int32), 0, w - 1)
        v0 = np.clip(np.round(p0[:, 1]).astype(np.int32), 0, h - 1)
        u1 = np.clip(np.round(p1[:, 0]).astype(np.int32), 0, w - 1)
        v1 = np.clip(np.round(p1[:, 1]).astype(np.int32), 0, h - 1)

        d0 = prev_depth[v0, u0]
        d1 = cur_depth[v1, u1]
        valid = (
            np.isfinite(d0)
            & np.isfinite(d1)
            & (d0 >= 0.25)
            & (d0 <= 4.0)
            & (d1 >= 0.25)
            & (d1 <= 4.0)
        )
        if int(np.count_nonzero(valid)) < 8:
            return None

        T_cb = self._camera.cam_to_body_matrix()
        R_cb = T_cb[:3, :3]
        t_cb = T_cb[:3, 3]

        def _lift(uu: np.ndarray, vv: np.ndarray, dd: np.ndarray) -> np.ndarray:
            xc = (uu - intr.cx) * dd / intr.fx
            yc = (vv - intr.cy) * dd / intr.fy
            cam = np.stack((xc, yc, dd), axis=-1).astype(np.float32)
            return cam @ R_cb.T + t_cb

        b0 = _lift(p0[valid, 0], p0[valid, 1], d0[valid])[:, :2]  # (M, 2) XY plane
        b1 = _lift(p1[valid, 0], p1[valid, 1], d1[valid])[:, :2]

        # estimate planar rigid motion: static point moves by -robot_motion in body frame
        # b0 ≈ R_robot @ b1 + t_robot
        c0 = b0.mean(axis=0)
        c1 = b1.mean(axis=0)
        H = (b1 - c1).T @ (b0 - c0)
        U, _, Vt = np.linalg.svd(H)
        R = Vt.T @ U.T
        if np.linalg.det(R) < 0:
            Vt[-1, :] *= -1
            R = Vt.T @ U.T
        t = c0 - R @ c1

        # one refinement pass rejecting outlier correspondences (> 6 cm residual)
        pred0 = b1 @ R.T + t
        err = np.linalg.norm(pred0 - b0, axis=1)
        inliers_mask = err < 0.06
        inlier_count = int(np.count_nonzero(inliers_mask))
        if inlier_count < 6:
            return None

        b0_in = b0[inliers_mask]
        b1_in = b1[inliers_mask]
        c0 = b0_in.mean(axis=0)
        c1 = b1_in.mean(axis=0)
        H = (b1_in - c1).T @ (b0_in - c0)
        U, _, Vt = np.linalg.svd(H)
        R = Vt.T @ U.T
        if np.linalg.det(R) < 0:
            Vt[-1, :] *= -1
            R = Vt.T @ U.T
        t = c0 - R @ c1

        dyaw_deg = math.degrees(math.atan2(float(R[1, 0]), float(R[0, 0])))
        return float(t[0]), float(t[1]), float(dyaw_deg), inlier_count

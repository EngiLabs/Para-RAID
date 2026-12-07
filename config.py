from os import getenv as getenvy
from dotenv import load_dotenv

load_dotenv(".envy")


TELEGRAM_BOT_TOKEN = getenvy("TELEGRAM_BOT_TOKEN")
ALLOWED_USERS = tuple(int(uid.strip()) for uid in getenvy("ALLOWED_USERS", "skill issue").split(",") if uid.strip())

SERVER_HOST =     getenvy("SERVER_HOST")
SERVER_PORT = int(getenvy("SERVER_PORT", "skill issue"))

_DEFAULT_API_HOST = "127.0.0.1" if SERVER_HOST in ("0.0.0.0", "", None) else SERVER_HOST
RAID_API_URL = getenvy("RAID_API_URL", f"http://{_DEFAULT_API_HOST}:{SERVER_PORT}")

MAX_LINEAR_SPEED_MMS = float(getenvy("MAX_LINEAR_SPEED_MMS", "skill issue"))
DEFAULT_SPEED_MMS = float(getenvy("DEFAULT_SPEED_MMS", "skill issue"))
DEFAULT_SPEED_MPS = float(getenvy("DEFAULT_SPEED_MPS", "skill issue"))
SECONDS_PER_90_DEG = float(getenvy("SECONDS_PER_90_DEG", "skill issue"))
TEXT_RPC_TIMEOUT = float(getenvy("TEXT_RPC_TIMEOUT", "skill issue"))

DEPTH_MODEL_ID = getenvy("DEPTH_MODEL_ID", "skill issue")
DEPTH_DEVICE = getenvy("DEPTH_DEVICE", "skill issue")
DEPTH_FP16 = getenvy("DEPTH_FP16", "skill issue").lower() == "true"
DEPTH_MAX_RANGE_M = float(getenvy("DEPTH_MAX_RANGE_M", "skill issue"))
DEPTH_MIN_RANGE_M = float(getenvy("DEPTH_MIN_RANGE_M", "skill issue"))
DEPTH_SCALE = float(getenvy("DEPTH_SCALE", "skill issue"))
VISION_STRIDE = int(getenvy("VISION_STRIDE", "skill issue"))

# Camera geometry & calibration
CAMERA_HFOV_DEG = float(getenvy("CAMERA_HFOV_DEG", "skill issue"))
CAMERA_HEIGHT_M = float(getenvy("CAMERA_HEIGHT_M", "skill issue"))
CAMERA_PITCH_DEG = float(getenvy("CAMERA_PITCH_DEG", "skill issue"))
RANSAC_FLOOR_ALIGN = getenvy("RANSAC_FLOOR_ALIGN", "skill issue").lower() == "true"

MAP_VOXEL_SIZE_M = float(getenvy("MAP_VOXEL_SIZE_M", "skill issue"))
MAP_MAX_POINTS = int(getenvy("MAP_MAX_POINTS", "skill issue"))
MAP_POINT_TTL_S = float(getenvy("MAP_POINT_TTL_S", "skill issue"))
GRID_CELL_SIZE_M = float(getenvy("GRID_CELL_SIZE_M", "skill issue"))
GRID_SIZE_M = float(getenvy("GRID_SIZE_M", "skill issue"))
ROBOT_RADIUS_M = float(getenvy("ROBOT_RADIUS_M", "skill issue"))

CLIMB_MAX_SLOPE_DEG = float(getenvy("CLIMB_MAX_SLOPE_DEG", "skill issue"))
CLIMB_MAX_STEP_M = float(getenvy("CLIMB_MAX_STEP_M", "skill issue"))
OBSTACLE_MIN_HEIGHT_M = float(getenvy("OBSTACLE_MIN_HEIGHT_M", "skill issue"))
ROBOT_CLEARANCE_HEIGHT_M = float(getenvy("ROBOT_CLEARANCE_HEIGHT_M", "skill issue"))
NAV_LOOP_HZ = float(getenvy("NAV_LOOP_HZ", "skill issue"))
CAMERA_STALL_TIMEOUT_S = float(getenvy("CAMERA_STALL_TIMEOUT_S", "skill issue"))

DEBUG_VIDEO_SOURCE = getenvy("DEBUG_VIDEO_SOURCE", "skill issue")

GAIT_MAP = {
    "push": 0,
    "trot": 1,
    "creep": 2,
}

DIRECTION_ID_MAP = {
    "forward":      1,
    "backward":    -1,
    "left":         2,
    "turn_left":    2,
    "right":        3,
    "turn_right":   3,
    "strafe_left":  4,
    "strafe_right": 5,
}

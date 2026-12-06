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
DEFAULT_SPEED_MPS = float(getenvy("DEFAULT_SPEED_MPS", "skill issue"))
SECONDS_PER_90_DEG = float(getenvy("SECONDS_PER_90_DEG", "skill issue"))
TEXT_RPC_TIMEOUT = float(getenvy("TEXT_RPC_TIMEOUT", "skill issue"))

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

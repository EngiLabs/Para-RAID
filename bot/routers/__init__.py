from .camera import router as camera_router
from .movement import router as movement_router
from .navigation import router as navigation_router
from .start import router as start_router
from .telemetry import router as telemetry_router
from .NLU import router as NLU_router
from .admin_stuff import router as admin_stuff_router


__all__ = ("camera_router", "movement_router", "navigation_router", "start_router", "telemetry_router", "NLU_router",
           "admin_stuff_router")

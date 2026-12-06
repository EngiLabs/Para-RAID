from fastapi import APIRouter

from .command import router as command_router
from .map import router as map_router
from .photo import router as photo_router
from .status import router as status_router
from .NLU import router as NLU_router


api_router = APIRouter()
api_router.include_router(command_router)
api_router.include_router(map_router)
api_router.include_router(photo_router)
api_router.include_router(status_router)
api_router.include_router(NLU_router)


__all__ = ("api_router",)

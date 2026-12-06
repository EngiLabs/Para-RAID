from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse

router = APIRouter()


@router.get("/map")
async def map_page() -> FileResponse:
    return FileResponse("server/html/map.html", headers={"Cache-Control": "no-store"})

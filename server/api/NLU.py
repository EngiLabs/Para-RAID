from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from core import raid


class TextCommandRequest(BaseModel):
    text: str = Field(..., min_length=1)
    execute: bool = True
    wait_execution: bool = True


router = APIRouter()


@router.post("/text")
async def post_text_command(req: TextCommandRequest) -> dict[str, Any]:
    if not raid.is_connected:
        raise HTTPException(status_code=503, detail="unit not connected")
    return await raid.send_text_command(
        req.text,
        execute=req.execute,
        wait_execution=req.wait_execution,
    )


@router.get("/text/{req_id}")
async def get_text_execution(req_id: str) -> dict[str, Any]:
    if not raid.is_connected:
        raise HTTPException(status_code=503, detail="unit not connected")
    return await raid.wait_text_execution(req_id)

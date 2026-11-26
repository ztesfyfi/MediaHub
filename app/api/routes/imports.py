from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.dependencies import require_admin
from app.services.config_parser import preview_config
from app.services.remote_fetch import fetch_remote_config
from app.services.url_safety import UnsafeSourceUrl

router = APIRouter(prefix="/imports", tags=["配置导入"], dependencies=[Depends(require_admin)])


class ContentPreviewRequest(BaseModel):
    filename: str | None = Field(default=None, max_length=200)
    content: str = Field(min_length=1)


class RemotePreviewRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2048)


@router.post("/preview")
def preview_content(payload: ContentPreviewRequest) -> dict[str, Any]:
    try:
        return preview_config(payload.content, payload.filename)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/remote-preview")
async def preview_remote(payload: RemotePreviewRequest) -> dict[str, Any]:
    try:
        fetched = await fetch_remote_config(payload.url)
        parsed = preview_config(fetched.pop("content"), filename=fetched["final_url"])
        return {"fetch": fetched, "preview": parsed}
    except (UnsafeSourceUrl, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.services.search_aggregator import search_titles

router = APIRouter(prefix="/search", tags=["影视搜索"])


@router.get("")
async def search(
    keyword: str = Query(min_length=1, max_length=120),
    runtime: Literal["jar", "python"] = Query(...),
    page: int = Query(default=1, ge=1, le=100),
    media_type: str = Query(default="all", pattern="^(all|movie|tv|unknown)$"),
    db: Session = Depends(get_db),
) -> dict:
    keyword = keyword.strip()
    if not keyword:
        raise HTTPException(status_code=422, detail="搜索片名不能为空")
    return await search_titles(db, keyword, runtime, page, media_type)

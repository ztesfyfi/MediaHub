"""Direct-URL CMS catalog search endpoints for day-to-day self-use."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.db import get_db
from app.services.catalog_search import expand_searchable_sites, search_catalog

router = APIRouter(prefix="/catalog", tags=["直连片库搜索"])


@router.get("/search")
async def search(
    keyword: str = Query(min_length=1, max_length=120),
    page: int = Query(default=1, ge=1, le=100),
    media_type: str = Query(default="all", pattern="^(all|movie|tv)$"),
    db: Session = Depends(get_db),
) -> dict:
    keyword = keyword.strip()
    if not keyword:
        raise HTTPException(status_code=422, detail="搜索片名不能为空")
    return await search_catalog(db, keyword, page, media_type)


@router.get("/sites")
async def sites(db: Session = Depends(get_db)) -> dict:
    rows = await expand_searchable_sites(db)
    return {
        "count": len(rows),
        "sites": [
            {
                "source_id": row["source_id"],
                "source_name": row["source_name"],
                "site_name": row["site_name"],
                "priority": row["priority"],
            }
            for row in rows
        ],
    }

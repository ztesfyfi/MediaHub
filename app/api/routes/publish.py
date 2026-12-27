"""Stable, versioned TVBox JSON publication."""
from __future__ import annotations

import hashlib
import hmac
import json

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin
from app.core.config import settings
from app.db import get_db
from app.models import PublishSnapshot, SiteEndpoint

router = APIRouter(tags=["TVBox 发布"])
admin = APIRouter(prefix="/api/v1/publish", dependencies=[Depends(require_admin)])


# Only L2-verified HTTP CMS endpoints are eligible for public output.
# Plugin/JAR/JS nodes remain excluded until a separately sandboxed runtime artifact exists.
def _payload(db: Session) -> dict:
    endpoints = list(db.scalars(
        select(SiteEndpoint)
        .where(
            SiteEndpoint.status == "healthy",
            SiteEndpoint.api_kind == "url",
            SiteEndpoint.searchable.is_(True),
            SiteEndpoint.site_type.in_([0, 1]),
        )
        .order_by(SiteEndpoint.name.asc(), SiteEndpoint.identity_key.asc())
    ).all())
    sites = []
    for endpoint in endpoints:
        sites.append({
            "key": f"mediahub-{endpoint.identity_key[:16]}",
            "name": endpoint.name,
            "type": endpoint.site_type,
            "api": endpoint.api,
            "searchable": 1,
            "quickSearch": 1 if endpoint.quick_search else 0,
            "filterable": 1 if endpoint.filterable else 0,
        })
    return {"sites": sites}


def _digest(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _create_snapshot(db: Session, payload: dict, note: str | None = None) -> PublishSnapshot:
    current = db.scalar(select(func.max(PublishSnapshot.version))) or 0
    snapshot = PublishSnapshot(
        version=current + 1,
        payload=payload,
        sha256=_digest(payload),
        source_count=len(payload.get("sites", [])),
        note=note,
    )
    db.add(snapshot)
    db.commit()
    db.refresh(snapshot)
    return snapshot


@admin.post("/snapshot", status_code=status.HTTP_201_CREATED)
def create_publish_snapshot(note: str | None = None, db: Session = Depends(get_db)) -> dict:
    snapshot = _create_snapshot(db, _payload(db), note)
    return {
        "id": snapshot.id,
        "version": snapshot.version,
        "sha256": snapshot.sha256,
        "source_count": snapshot.source_count,
        "created_at": snapshot.created_at,
    }


@admin.get("/snapshots")
def list_publish_snapshots(limit: int = 20, db: Session = Depends(get_db)) -> list[dict]:
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=422, detail="limit 必须在 1-100 之间")
    rows = db.scalars(
        select(PublishSnapshot).order_by(PublishSnapshot.version.desc()).limit(limit)
    ).all()
    return [{
        "id": row.id,
        "version": row.version,
        "sha256": row.sha256,
        "source_count": row.source_count,
        "note": row.note,
        "created_at": row.created_at,
    } for row in rows]


@admin.post("/rollback/{snapshot_id}", status_code=status.HTTP_201_CREATED)
def rollback_publish_snapshot(snapshot_id: int, db: Session = Depends(get_db)) -> dict:
    previous = db.get(PublishSnapshot, snapshot_id)
    if previous is None:
        raise HTTPException(status_code=404, detail="发布快照不存在")
    snapshot = _create_snapshot(db, previous.payload, f"rollback from v{previous.version}")
    return {
        "id": snapshot.id,
        "version": snapshot.version,
        "sha256": snapshot.sha256,
        "source_count": snapshot.source_count,
        "rolled_back_from": previous.version,
    }


@router.get("/p/{token}.json", include_in_schema=False)
def public_tvbox_subscription(token: str, db: Session = Depends(get_db)) -> JSONResponse:
    expected = settings.publish_token
    if not expected or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=404, detail="订阅不存在")
    snapshot = db.scalar(select(PublishSnapshot).order_by(PublishSnapshot.version.desc()).limit(1))
    if snapshot is None:
        raise HTTPException(status_code=404, detail="尚未生成发布快照")
    return JSONResponse(
        content=snapshot.payload,
        headers={
            "ETag": f'"{snapshot.sha256}"',
            "Cache-Control": "public, max-age=300",
            "X-MediaHub-Publish-Version": str(snapshot.version),
        },
    )


router.include_router(admin)

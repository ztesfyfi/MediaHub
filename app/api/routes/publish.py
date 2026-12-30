"""Stable, versioned TVBox JSON publication."""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse, JSONResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin
from app.core.config import settings
from app.db import get_db
from app.models import ProviderArtifact, PublishSnapshot, SiteEndpoint, Source
from app.services.tasks import tasks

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


@admin.get("/status")
def publish_status(db: Session = Depends(get_db)) -> dict:
    """Admin-only dashboard summary for the current published snapshot."""
    latest = db.scalar(
        select(PublishSnapshot).order_by(PublishSnapshot.version.desc()).limit(1)
    )
    eligible_count = int(db.scalar(
        select(func.count(SiteEndpoint.id)).where(
            SiteEndpoint.status == "healthy",
            SiteEndpoint.api_kind == "url",
            SiteEndpoint.searchable.is_(True),
            SiteEndpoint.site_type.in_([0, 1]),
        )
    ) or 0)
    recent_l1_failures = int(db.scalar(
        select(func.count(SiteEndpoint.id)).where(
            SiteEndpoint.last_check_level == "L1",
            SiteEndpoint.last_check_status == "fail",
        )
    ) or 0)
    return {
        "version": latest.version if latest else None,
        "created_at": latest.created_at if latest else None,
        "source_count": latest.source_count if latest else 0,
        "eligible_count": eligible_count,
        "recent_l1_failures": recent_l1_failures,
        "subscription_path": f"/p/{settings.publish_token}.json" if settings.publish_token else None,
    }


@admin.get("/preview")
def preview_publish_payload(db: Session = Depends(get_db)) -> dict:
    """Preview exactly the same endpoint set used by immutable snapshot creation."""
    payload = _payload(db)
    sites = payload.get("sites", [])
    return {
        "source_count": len(sites),
        "preview_limit": 50,
        "sites": sites[:50],
        "truncated": len(sites) > 50,
        "eligibility_policy": {
            "endpoint_status": "healthy",
            "api_kind": "url",
            "searchable": True,
            "site_type": [0, 1],
            "source_quality_score_is_gate": False,
            "source_status_is_gate": False,
        },
    }


@admin.post("/snapshot", status_code=status.HTTP_201_CREATED)
def create_publish_snapshot(note: str | None = None, db: Session = Depends(get_db)) -> dict:
    if not tasks.try_acquire_source_pool():
        raise HTTPException(status_code=409, detail="来源检测或批量修改正在执行，请完成后再生成发布快照")
    try:
        snapshot = _create_snapshot(db, _payload(db), note)
        return {
            "id": snapshot.id,
            "version": snapshot.version,
            "sha256": snapshot.sha256,
            "source_count": snapshot.source_count,
            "created_at": snapshot.created_at,
        }
    finally:
        tasks.release_source_pool()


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


@router.get("/p/{token}/{runtime}.json", include_in_schema=False)
def public_runtime_profile(
    token: str,
    runtime: str,
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Publish a runtime-specific provider manifest without cross-runtime fallback."""
    expected = settings.publish_token
    if not expected or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=404, detail="订阅不存在")
    if runtime not in {"jar", "python"}:
        raise HTTPException(status_code=404, detail="运行时配置不存在")
    rows = db.execute(
        select(ProviderArtifact, Source)
        .join(Source, Source.id == ProviderArtifact.source_id)
        .where(
            ProviderArtifact.runtime == runtime,
            ProviderArtifact.enabled.is_(True),
            ProviderArtifact.verified.is_(True),
            ProviderArtifact.protocol == "mediahub-provider-v1",
            Source.enabled.is_(True),
            Source.status == "active",
        )
        .order_by(Source.quality_score.desc().nullslast(), Source.id.asc())
        .limit(32)
    ).all()
    providers = [{
        "source_id": source.id,
        "name": source.name,
        "version": artifact.version,
        "sha256": artifact.sha256,
        "protocol": artifact.protocol,
        "capabilities": artifact.capabilities or [],
        "timeout_seconds": artifact.timeout_seconds,
        "artifact_url": f"/p/{token}/artifacts/{artifact.id}",
    } for artifact, source in rows]
    payload = {
        "profile": f"mediahub-{runtime}-v1",
        "runtime": runtime,
        "protocol": "mediahub-provider-v1",
        "search_endpoint": f"/api/v1/search?runtime={runtime}",
        "detail_endpoint": f"/api/v1/detail?runtime={runtime}",
        "providers": providers,
    }
    digest = _digest(payload)
    return JSONResponse(
        content=payload,
        headers={
            "ETag": f'"{digest}"',
            "Cache-Control": "public, max-age=300",
            "X-MediaHub-Runtime": runtime,
        },
    )


@router.get("/p/{token}/artifacts/{artifact_id}", include_in_schema=False)
def public_runtime_artifact(
    token: str,
    artifact_id: int,
    db: Session = Depends(get_db),
) -> FileResponse:
    """Serve only enabled, verified artifacts through the publication token."""
    expected = settings.publish_token
    if not expected or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=404, detail="资源不存在")
    row = db.get(ProviderArtifact, artifact_id)
    if row is None or not row.enabled or not row.verified or row.protocol != "mediahub-provider-v1":
        raise HTTPException(status_code=404, detail="资源不存在")
    source = db.get(Source, row.source_id)
    if source is None or not source.enabled or source.status != "active":
        raise HTTPException(status_code=404, detail="资源不存在")
    root = Path(settings.providers_dir).resolve() / str(source.id) / row.runtime / row.version
    entry = (root / row.entry).resolve()
    if root not in entry.parents or not entry.is_file():
        raise HTTPException(status_code=404, detail="资源不存在")
    digest = hashlib.sha256(entry.read_bytes()).hexdigest()
    if not hmac.compare_digest(digest, row.sha256):
        raise HTTPException(status_code=409, detail="资源校验失败")
    media_type = "application/java-archive" if row.runtime == "jar" else "text/x-python"
    return FileResponse(entry, media_type=media_type, filename=row.entry, headers={
        "ETag": f'"{row.sha256}"',
        "Cache-Control": "public, max-age=300, immutable",
    })


@router.get("/p/{token}.json", include_in_schema=False)
def public_tvbox_subscription(
    token: str,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    expected = settings.publish_token
    if not expected or not hmac.compare_digest(token, expected):
        raise HTTPException(status_code=404, detail="订阅不存在")
    snapshot = db.scalar(select(PublishSnapshot).order_by(PublishSnapshot.version.desc()).limit(1))
    if snapshot is None:
        raise HTTPException(status_code=404, detail="尚未生成发布快照")

    etag = f'"{snapshot.sha256}"'
    modified_at = snapshot.created_at
    if modified_at.tzinfo is None:
        modified_at = modified_at.replace(tzinfo=timezone.utc)
    modified_at = modified_at.astimezone(timezone.utc).replace(microsecond=0)
    last_modified = format_datetime(modified_at, usegmt=True)
    headers = {
        "ETag": etag,
        "Last-Modified": last_modified,
        "Cache-Control": "public, max-age=300",
        "X-MediaHub-Publish-Version": str(snapshot.version),
    }

    # If-None-Match takes precedence over If-Modified-Since for GET requests.
    if_none_match = request.headers.get("if-none-match")
    not_modified = False
    if if_none_match:
        candidates = [value.strip() for value in if_none_match.split(",")]
        not_modified = "*" in candidates or etag in candidates or any(
            value.startswith("W/") and value[2:] == etag for value in candidates
        )
    else:
        if_modified_since = request.headers.get("if-modified-since")
        if if_modified_since:
            try:
                since = parsedate_to_datetime(if_modified_since)
                if since.tzinfo is None:
                    since = since.replace(tzinfo=timezone.utc)
                not_modified = modified_at <= since.astimezone(timezone.utc).replace(microsecond=0)
            except (TypeError, ValueError, OverflowError):
                not_modified = False

    if not_modified:
        return Response(status_code=304, headers=headers)
    return JSONResponse(content=snapshot.payload, headers=headers)


router.include_router(admin)

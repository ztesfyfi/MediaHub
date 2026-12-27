from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin
from app.db import get_db
from app.models import SiteEndpoint, SiteEndpointCheck, Source, SourceSiteLink
from app.services.site_probe import probe_site_endpoint
from app.services.remote_fetch import fetch_remote_config
from app.services.site_endpoints import extract_sites_from_config

router = APIRouter(
    prefix="/site-endpoints",
    tags=["站点节点池"],
    dependencies=[Depends(require_admin)],
)


@router.post("/extract/{source_id}")
async def extract_source_sites(source_id: int, db: Session = Depends(get_db)) -> dict:
    """Fetch one raw config and upsert every safely parsed site into the endpoint pool."""
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="配置来源不存在")
    try:
        fetched = await fetch_remote_config(source.url)
        content = fetched.get("content", "")
        if not content:
            raise HTTPException(status_code=422, detail="来源返回空配置")
        result = extract_sites_from_config(db, source, content)
    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        raise HTTPException(status_code=502, detail=f"拉取或解析配置失败：{str(exc)[:300]}") from exc
    return result


@router.get("")
def list_site_endpoints(
    status_filter: str | None = Query(default=None, alias="status"),
    api_kind: str | None = Query(default=None, pattern="^(url|plugin)$"),
    searchable: bool | None = Query(default=None),
    source_id: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    statement = select(SiteEndpoint).order_by(SiteEndpoint.updated_at.desc(), SiteEndpoint.id.desc())
    if status_filter:
        statement = statement.where(SiteEndpoint.status == status_filter)
    if api_kind:
        statement = statement.where(SiteEndpoint.api_kind == api_kind)
    if searchable is not None:
        statement = statement.where(SiteEndpoint.searchable.is_(searchable))
    if source_id is not None:
        statement = statement.join(SourceSiteLink).where(SourceSiteLink.source_id == source_id)
    total = db.scalar(select(func.count()).select_from(statement.subquery())) or 0
    items = list(db.scalars(statement.offset(offset).limit(limit)).unique().all())
    result = []
    for site in items:
        result.append({
            "id": site.id,
            "name": site.name,
            "site_key": site.site_key,
            "api": site.api,
            "api_kind": site.api_kind,
            "site_type": site.site_type,
            "searchable": site.searchable,
            "quick_search": site.quick_search,
            "filterable": site.filterable,
            "status": site.status,
            "last_check_status": site.last_check_status,
            "last_http_status": site.last_http_status,
            "last_response_ms": site.last_response_ms,
            "last_error": site.last_error,
            "last_checked_at": site.last_checked_at,
            "last_success_at": site.last_success_at,
            "consecutive_failures": site.consecutive_failures,
            "source_count": len(site.source_links),
            "metadata": site.metadata_json or {},
        })
    return {"total": total, "offset": offset, "limit": limit, "items": result}


@router.get("/summary")
def site_endpoint_summary(db: Session = Depends(get_db)) -> dict:
    rows = db.execute(
        select(SiteEndpoint.status, func.count(SiteEndpoint.id)).group_by(SiteEndpoint.status)
    ).all()
    statuses = {key: count for key, count in rows}
    total = sum(statuses.values())
    return {
        "total": total,
        "pending": statuses.get("pending", 0),
        "healthy": statuses.get("healthy", 0),
        "degraded": statuses.get("degraded", 0),
        "quarantined": statuses.get("quarantined", 0),
        "unsupported": statuses.get("unsupported", 0),
        "by_status": statuses,
        "note": "这里只统计独立站点节点；配置来源 HTTP 200 不代表节点已验证存活。",
    }



@router.post("/{site_id}/probe")
async def probe_one_site(
    site_id: int,
    level: str = Query(default="L1", pattern="^(L1|L2)$"),
    db: Session = Depends(get_db),
) -> dict:
    site = db.get(SiteEndpoint, site_id)
    if site is None:
        raise HTTPException(status_code=404, detail="站点节点不存在")
    return await probe_site_endpoint(db, site, level)


@router.get("/{site_id}/checks")
def site_check_history(
    site_id: int,
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict:
    site = db.get(SiteEndpoint, site_id)
    if site is None:
        raise HTTPException(status_code=404, detail="站点节点不存在")
    checks = list(db.scalars(
        select(SiteEndpointCheck)
        .where(SiteEndpointCheck.site_id == site_id)
        .order_by(SiteEndpointCheck.checked_at.desc(), SiteEndpointCheck.id.desc())
        .limit(limit)
    ).all())
    return {
        "site_id": site_id,
        "items": [{
            "id": item.id,
            "level": item.level,
            "status": item.status,
            "http_status": item.http_status,
            "response_ms": item.response_ms,
            "content_type": item.content_type,
            "message": item.message,
            "checked_at": item.checked_at,
        } for item in checks],
    }



@router.post("/probe-pending")
async def probe_pending_sites(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> dict:
    """Probe deduplicated pending nodes once each: L1 first, then L2 only if reachable."""
    sites = list(db.scalars(
        select(SiteEndpoint)
        .where(SiteEndpoint.status == "pending", SiteEndpoint.api_kind == "url")
        .order_by(SiteEndpoint.id.asc())
        .limit(limit)
    ).all())
    results = []
    for site in sites:
        l1 = await probe_site_endpoint(db, site, "L1")
        l2 = None
        if l1.get("status") == "ok":
            l2 = await probe_site_endpoint(db, site, "L2")
        results.append({
            "site_id": site.id,
            "name": site.name,
            "l1": l1,
            "l2": l2,
            "final_status": site.status,
        })
    return {
        "processed": len(results),
        "l1_passed": sum(1 for item in results if item["l1"].get("status") == "ok"),
        "l2_passed": sum(1 for item in results if item["l2"] and item["l2"].get("status") == "ok"),
        "items": results,
        "note": "节点先按 API 身份去重入池，再逐个执行 L1；只有 L1 通过才执行 L2。",
    }

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from pydantic import ValidationError

from app.api.dependencies import require_admin
from app.api.schemas import ProbeResult, SourceBulkImportRequest, SourceCreate, SourceRead, SourceUpdate
from app.db import get_db
from app.models import Source, SourceCheck
from app.services.probe import LEVEL_BASIC, probe_source
from app.services.source_import import parse_source_lines

router = APIRouter(
    prefix="/sources",
    tags=["接口来源"],
    dependencies=[Depends(require_admin)],
)


def _fill_last_check(db: Session, sources: list[Source]) -> None:
    """为来源列表填充最近一次检测状态（单条 SQL，避免 N+1）。"""
    if not sources:
        return
    ids = [s.id for s in sources]
    latest = db.execute(
        select(SourceCheck.source_id, SourceCheck.status)
        .where(SourceCheck.source_id.in_(ids))
        .order_by(SourceCheck.source_id, SourceCheck.checked_at.desc())
    ).all()
    latest_map: dict[int, str] = {}
    for source_id, check_status in latest:
        if source_id not in latest_map:
            latest_map[source_id] = check_status
    for source in sources:
        source.last_check_status = latest_map.get(source.id)


@router.get("", response_model=list[SourceRead])
def list_sources(
    status_filter: str | None = Query(default=None, alias="status"),
    source_type: str | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[Source]:
    statement = select(Source).order_by(Source.updated_at.desc()).offset(offset).limit(limit)
    if status_filter:
        statement = statement.where(Source.status == status_filter)
    if source_type:
        statement = statement.where(Source.source_type == source_type)
    sources = list(db.scalars(statement).all())
    _fill_last_check(db, sources)
    return sources


@router.post("", response_model=SourceRead, status_code=status.HTTP_201_CREATED)
def create_source(payload: SourceCreate, db: Session = Depends(get_db)) -> Source:
    source = Source(
        name=payload.name,
        source_type=payload.source_type,
        url=payload.url,
        source_group=payload.source_group,
        notes=payload.notes,
        status="candidate",
        enabled=True,
    )
    db.add(source)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="这个来源地址已存在") from exc
    db.refresh(source)
    return source


@router.post("/import-text")
def import_sources_from_text(
    payload: SourceBulkImportRequest,
    db: Session = Depends(get_db),
) -> dict:
    """Import a curated list of source URLs without fetching them."""
    try:
        parsed, line_errors = parse_source_lines(payload.content)
    except ValueError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc

    existing_urls = set(
        db.scalars(select(Source.url).where(Source.url.in_([url for _, _, url in parsed]))).all()
    ) if parsed else set()
    created = []
    duplicates = 0
    invalid = list(line_errors)

    for line_number, name, url in parsed:
        if url in existing_urls:
            duplicates += 1
            continue
        try:
            source_payload = SourceCreate(
                name=name,
                source_type=payload.source_type,
                url=url,
                source_group=payload.source_group,
            )
        except ValidationError as exc:
            invalid.append({
                "line": str(line_number),
                "message": "; ".join(
                    f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                    for error in exc.errors()
                )[:400],
                "value": url[:200],
            })
            continue

        source = Source(
            name=source_payload.name,
            source_type=source_payload.source_type,
            url=source_payload.url,
            source_group=source_payload.source_group,
            status="candidate",
            enabled=True,
        )
        db.add(source)
        existing_urls.add(url)
        created.append(source)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="导入期间来源地址发生冲突，请刷新后重试") from exc

    return {
        "created": len(created),
        "duplicates": duplicates,
        "invalid_count": len(invalid),
        "items": [{"name": item.name, "url": item.url} for item in created],
        "errors": invalid[:100],
        "message": f"导入完成：新增 {len(created)} 条，重复 {duplicates} 条，异常 {len(invalid)} 条",
    }


@router.get("/{source_id}", response_model=SourceRead)
def get_source(source_id: int, db: Session = Depends(get_db)) -> Source:
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    _fill_last_check(db, [source])
    return source


def _record_check(db: Session, source: Source, result: dict) -> None:
    """把检测结果写入 source_checks 并更新来源的最近检测信息。"""
    from app.models import utc_now

    check = SourceCheck(
        source_id=source.id,
        level=result["level"],
        status=result["status"],
        http_status=result.get("http_status"),
        response_ms=result.get("response_ms"),
        site_count=result.get("site_count", 0),
        searchable=result.get("searchable"),
        detected_type=result.get("detected_type"),
        message=result.get("message"),
    )
    db.add(check)
    from app.services.quality import score_source
    source.quality_score, source.quality_tier = score_source(result)
    source.content_fingerprint = result.get("content_fingerprint")
    source.duplicate_of = None
    if source.content_fingerprint:
        duplicate = db.scalar(select(Source).where(Source.content_fingerprint == source.content_fingerprint, Source.id != source.id).order_by(Source.id.asc()).limit(1))
        if duplicate is not None:
            source.duplicate_of = duplicate.duplicate_of or duplicate.id
            source.quality_tier = "重复"
            source.status = "quarantined"
            source.enabled = False
    if source.quality_tier == "淘汰":
        source.status = "quarantined"
        source.enabled = False
    elif source.quality_tier == "优选":
        # 评分只决定进入优选池；不会自动发布到正式配置。
        if source.status == "quarantined":
            source.status = "candidate"
            source.enabled = True
    source.source_metadata = {
        **(source.source_metadata or {}),
        "last_quality": {
            "score": source.quality_score,
            "tier": source.quality_tier,
            "site_count": result.get("site_count", 0),
            "searchable": result.get("searchable"),
            "detected_type": result.get("detected_type"),
        },
    }
    source.last_checked_at = utc_now()
    source.last_check_level = result["level"]
    source.last_check_status = result["status"]
    # 可达即回到候选池；不可达则隔离，便于人工复核。不自动启用为 active。
    if result["status"] == "ok" and source.status == "quarantined":
        source.status = "candidate"
        source.enabled = True
    elif result["status"] == "fail" and source.status == "active":
        source.status = "quarantined"
    db.commit()


@router.post("/{source_id}/probe", response_model=ProbeResult)
async def probe_single_source(
    source_id: int,
    level: str = Query(default=LEVEL_BASIC, pattern="^(L1|L2)$"),
    db: Session = Depends(get_db),
) -> ProbeResult:
    """对单个来源执行可用性检测并记录结果。"""
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    result = await probe_source(source.url, level=level)
    _record_check(db, source, result)
    return ProbeResult(**result, quality_score=source.quality_score, quality_tier=source.quality_tier, recorded=True)


@router.post("/probe-all", response_model=list[ProbeResult])
async def probe_all_sources(
    level: str = Query(default=LEVEL_BASIC, pattern="^(L1|L2)$"),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[ProbeResult]:
    """批量检测来源（按更新时间取前 limit 个），逐条顺序执行以避免对端压力。"""
    sources = list(
        db.scalars(
            select(Source).where(Source.enabled.is_(True)).order_by(Source.updated_at.desc()).limit(limit)
        ).all()
    )
    results: list[ProbeResult] = []
    for source in sources:
        result = await probe_source(source.url, level=level)
        _record_check(db, source, result)
        results.append(ProbeResult(**result, quality_score=source.quality_score, quality_tier=source.quality_tier, recorded=True))
    return results


@router.patch("/{source_id}", response_model=SourceRead)
def update_source(source_id: int, payload: SourceUpdate, db: Session = Depends(get_db)) -> Source:
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")

    non_nullable = {"name", "source_type", "url", "status"}
    for field, value in payload.model_dump(exclude_unset=True).items():
        if value is None and field in non_nullable:
            continue
        if field == "status" and value == "disabled":
            source.enabled = False
        elif field == "status" and value in {"candidate", "active", "quarantined"}:
            source.enabled = True
        setattr(source, field, value)

    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="更新后的来源地址已被其他记录使用") from exc
    db.refresh(source)
    return source


@router.delete("/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
def disable_source(source_id: int, db: Session = Depends(get_db)) -> Response:
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    source.status = "disabled"
    source.enabled = False
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/quality/summary")
def quality_summary(db: Session = Depends(get_db)) -> dict:
    from sqlalchemy import func
    rows = db.execute(select(Source.quality_tier, func.count(Source.id)).group_by(Source.quality_tier)).all()
    counts = {tier or "unrated": count for tier, count in rows}
    return {
        "total": sum(counts.values()),
        "discovery_candidate": int(db.scalar(select(func.count(Source.id)).where(Source.status == "candidate")) or 0),
        "preferred": int(counts.get("优选", 0)),
        "active_output": int(db.scalar(select(func.count(Source.id)).where(Source.status == "active")) or 0),
        "target_output": 50,
        "unrated": int(counts.get("unrated", 0)),
        "tiers": counts,
        "policy": "完成 L2 搜索验证且评分达到 80 才能进入优选；正式输出必须人工确认。",
    }


@router.post("/{source_id}/promote")
def promote_source(source_id: int, db: Session = Depends(get_db)) -> dict:
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    if source.quality_tier != "优选" or source.quality_score is None or source.quality_score < 80:
        raise HTTPException(status_code=409, detail="该来源尚未达到优选标准；请先完成 L2 检测并复核")
    source.status = "active"
    source.enabled = True
    db.commit()
    return {"id": source.id, "status": source.status, "quality_score": source.quality_score}

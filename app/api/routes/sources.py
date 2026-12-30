from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import case, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from pydantic import ValidationError

from app.api.dependencies import require_admin
from app.api.schemas import ProbeResult, SourceBulkActionRequest, SourceBulkImportRequest, SourceCreate, SourceRead, SourceUpdate
from app.db import get_db
from app.models import Source, SourceCheck
from app.services.probe import LEVEL_BASIC, probe_source
from app.services.probe_tasks import run_probe_all
from app.services.source_check import record_check
from app.services.source_import import parse_source_lines
from app.services.tasks import tasks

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
    quality_tier: str | None = Query(default=None),
    min_score: int | None = Query(default=None, ge=0, le=100),
    max_score: int | None = Query(default=None, ge=0, le=100),
    last_check_status: str | None = Query(default=None, pattern="^(ok|warn|fail)$"),
    checked_after: datetime | None = Query(default=None),
    checked_before: datetime | None = Query(default=None),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
) -> list[Source]:
    latest_status_for_order = (
        select(SourceCheck.status)
        .where(SourceCheck.source_id == Source.id)
        .order_by(SourceCheck.checked_at.desc(), SourceCheck.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    statement = select(Source).order_by(
        case(
            (Source.status == "quarantined", 0),
            (latest_status_for_order == "fail", 1),
            else_=2,
        ),
        Source.updated_at.desc(),
    )
    if status_filter:
        statement = statement.where(Source.status == status_filter)
    if source_type:
        statement = statement.where(Source.source_type == source_type)
    if quality_tier:
        statement = statement.where(Source.quality_tier == quality_tier)
    if min_score is not None:
        statement = statement.where(Source.quality_score >= min_score)
    if max_score is not None:
        statement = statement.where(Source.quality_score <= max_score)
    if checked_after:
        statement = statement.where(Source.last_checked_at >= checked_after)
    if checked_before:
        statement = statement.where(Source.last_checked_at <= checked_before)
    if last_check_status:
        latest_status = (
            select(SourceCheck.status)
            .where(SourceCheck.source_id == Source.id)
            .order_by(SourceCheck.checked_at.desc(), SourceCheck.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        statement = statement.where(latest_status == last_check_status)
    sources = list(db.scalars(statement.offset(offset).limit(limit)).all())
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



@router.post("/bulk-action")
def bulk_source_action(payload: SourceBulkActionRequest, db: Session = Depends(get_db)) -> dict:
    if not tasks.try_acquire_source_pool():
        raise HTTPException(status_code=409, detail="来源检测或发布操作正在执行，请稍后重试")
    try:
        sources = list(db.scalars(select(Source).where(Source.id.in_(payload.ids))).all())
        found = {source.id for source in sources}
        missing = sorted(set(payload.ids) - found)

        if payload.action == "enable":
            for source in sources:
                source.enabled = True
                if source.status == "disabled":
                    source.status = "candidate"
            updated = len(sources)
            deleted = 0
        elif payload.action == "quarantine":
            for source in sources:
                source.status = "quarantined"
                source.enabled = True
            updated = len(sources)
            deleted = 0
        else:
            for source in sources:
                db.query(Source).filter(Source.duplicate_of == source.id).update(
                    {Source.duplicate_of: None}, synchronize_session=False
                )
                db.delete(source)
            updated = 0
            deleted = len(sources)

        db.commit()
        return {
            "action": payload.action,
            "requested": len(payload.ids),
            "updated": updated,
            "deleted": deleted,
            "missing_ids": missing,
        }
    finally:
        tasks.release_source_pool()


@router.get("/{source_id}", response_model=SourceRead)
def get_source(source_id: int, db: Session = Depends(get_db)) -> Source:
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    _fill_last_check(db, [source])
    return source


def _record_check(db: Session, source: Source, result: dict) -> None:
    """兼容旧调用名，实际实现见 app.services.source_check。"""
    record_check(db, source, result)


@router.post("/{source_id}/probe", response_model=ProbeResult)
async def probe_single_source(
    source_id: int,
    level: str = Query(default=LEVEL_BASIC, pattern="^(L1|L2)$"),
    db: Session = Depends(get_db),
) -> ProbeResult:
    """对单个来源执行可用性检测并记录结果。"""
    if not tasks.try_acquire_source_pool():
        raise HTTPException(status_code=409, detail="来源检测或发布操作正在执行")
    try:
        source = db.get(Source, source_id)
        if source is None:
            raise HTTPException(status_code=404, detail="来源不存在")
        result = await probe_source(source.url, level=level)
        _record_check(db, source, result)
        return ProbeResult(**result, quality_score=source.quality_score, quality_tier=source.quality_tier, recorded=True)
    finally:
        tasks.release_source_pool()


@router.post("/probe-all", status_code=status.HTTP_202_ACCEPTED)
async def probe_all_sources(
    level: str = Query(default=LEVEL_BASIC, pattern="^(L1|L2)$"),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    """启动批量检测后台任务，立即返回任务 ID。

    处理进度与逐条日志可通过 /api/v1/tasks/{task_id} 轮询查看，
    也会实时写入服务日志（docker logs 可见）。
    """
    if not tasks.try_acquire_source_pool():
        raise HTTPException(status_code=409, detail="已有来源检测或发布操作正在执行")
    try:
        task = tasks.create(kind="probe-all", total=0)
        tasks.log(task, f"已提交批量检测任务（等级 {level}，上限 {limit}）")
        tasks.spawn(run_probe_all(task, level, limit))
        return {"task_id": task.id, "status": task.status, "total": task.total}
    except Exception:
        tasks.release_source_pool()
        raise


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
        "quarantined": int(db.scalar(select(func.count(Source.id)).where(Source.status == "quarantined")) or 0),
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

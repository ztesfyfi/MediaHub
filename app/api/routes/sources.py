from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin
from app.api.schemas import SourceCreate, SourceRead, SourceUpdate
from app.db import get_db
from app.models import Source

router = APIRouter(
    prefix="/sources",
    tags=["接口来源"],
    dependencies=[Depends(require_admin)],
)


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
    return list(db.scalars(statement).all())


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


@router.get("/{source_id}", response_model=SourceRead)
def get_source(source_id: int, db: Session = Depends(get_db)) -> Source:
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="来源不存在")
    return source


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

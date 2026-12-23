"""UC share inventory endpoints; no account login, private API, or playback bypass."""

import re
from urllib.parse import urlsplit, urlunsplit

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin
from app.db import get_db
from app.models import CloudDriveShare

router = APIRouter(
    prefix="/uc/shares",
    tags=["UC 分享资源库"],
    dependencies=[Depends(require_admin)],
)
_ALLOWED_HOSTS = {"drive.uc.cn", "pan.uc.cn", "www.yun.cn", "yun.cn"}
_SHARE_PATH = re.compile(r"^/s/([A-Za-z0-9_-]{4,160})/?$")


def normalize_uc_share_url(value: str) -> tuple[str, str]:
    """Accept only known UC share hosts and canonical /s/{share_id} paths."""
    raw = value.strip().strip("<>()[]{}，。；;")
    try:
        parsed = urlsplit(raw if "://" in raw else "https://" + raw)
        host = (parsed.hostname or "").lower()
    except ValueError as exc:
        raise ValueError("分享链接 URL 格式不正确") from exc
    if parsed.scheme not in {"http", "https"} or host not in _ALLOWED_HOSTS:
        raise ValueError("不是受支持的 UC 网盘分享链接")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("分享链接端口格式不正确") from exc
    if parsed.username or parsed.password or port:
        raise ValueError("分享链接不允许包含账号信息或自定义端口")
    match = _SHARE_PATH.fullmatch(parsed.path)
    if not match:
        raise ValueError("UC 分享链接路径格式不正确，应为 /s/分享ID")
    # Query/fragment may contain share passwords or tracking tokens: never persist them.
    canonical = urlunsplit(("https", host, "/s/" + match.group(1), "", ""))
    return canonical, match.group(1)


def _guess_quality(text: str) -> str:
    value = text.lower()
    if re.search(r"(?<![a-z0-9])4k(?![a-z0-9])|2160p|uhd", value):
        return "4K"
    if re.search(r"1080p?|fhd", value):
        return "1080P"
    if re.search(r"720p?|hd", value):
        return "720P"
    return "未知"


class UCShareImportRequest(BaseModel):
    content: str = Field(min_length=1, max_length=512 * 1024)
    default_status: str = Field(default="candidate", pattern="^(candidate|archived)$")


class UCShareUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    file_name: str | None = Field(default=None, max_length=500)
    file_size_bytes: int | None = Field(default=None, ge=0, le=20 * 1024**4)
    quality_label: str | None = Field(default=None, pattern="^(4K|1080P|720P|未知)$")
    quality_evidence: str | None = Field(
        default=None,
        pattern="^(unverified|filename_hint|metadata_verified|playback_verified)$",
    )
    status: str | None = Field(
        default=None,
        pattern="^(candidate|archived|invalid|available)$",
    )
    notes: str | None = Field(default=None, max_length=4000)

    @field_validator("title", "file_name", "notes")
    @classmethod
    def trim_text(cls, value: str | None) -> str | None:
        return value.strip() if value is not None else None


def _read(row: CloudDriveShare) -> dict:
    return {
        "id": row.id,
        "provider": row.provider_code,
        "share_url": row.share_url,
        "share_id": row.share_id,
        "title": row.title,
        "file_name": row.file_name,
        "file_size_bytes": row.file_size_bytes,
        "quality_label": row.quality_label,
        "quality_evidence": row.quality_evidence,
        "status": row.status,
        "notes": row.notes,
        "imported_at": row.imported_at,
        "updated_at": row.updated_at,
    }


@router.post("/import-text")
def import_uc_shares(payload: UCShareImportRequest, db: Session = Depends(get_db)) -> dict:
    """Import UC share links; labels are hints, never proof of video quality."""
    lines = payload.content.splitlines()
    if len(lines) > 500:
        raise HTTPException(status_code=413, detail="单次最多导入 500 行")

    created: list[CloudDriveShare] = []
    duplicates = 0
    invalid = []
    seen: set[str] = set()
    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if not line or line.startswith(("#", ";")):
            continue
        parts = re.split(r"[,|]", line, maxsplit=1)
        if len(parts) == 2:
            label, candidate = parts[0].strip(), parts[1].strip()
        else:
            label, candidate = "", parts[0]
            found = re.search(r"https?://\S+|(?:drive|pan)\.uc\.cn/\S+", candidate)
            if found:
                candidate = found.group(0).rstrip("，。；;")
        try:
            url, share_id = normalize_uc_share_url(candidate)
        except ValueError as exc:
            invalid.append({"line": number, "message": str(exc), "value": candidate[:180]})
            continue

        if url in seen or db.scalar(select(CloudDriveShare.id).where(CloudDriveShare.share_url == url)):
            duplicates += 1
            continue
        seen.add(url)
        created.append(CloudDriveShare(
            share_url=url,
            share_id=share_id,
            title=label or None,
            # A pasted title is not necessarily the underlying filename. Keep evidence unverified.
            quality_label=_guess_quality(label),
            quality_evidence="unverified",
            status=payload.default_status,
        ))

    db.add_all(created)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="导入期间发生重复冲突，请刷新后重试") from exc
    for row in created:
        db.refresh(row)
    return {
        "created": len(created),
        "duplicates": duplicates,
        "invalid_count": len(invalid),
        "items": [_read(row) for row in created],
        "errors": invalid[:100],
        "message": f"UC 分享导入完成：新增 {len(created)} 条，重复 {duplicates} 条，异常 {len(invalid)} 条",
    }


@router.get("")
def list_uc_shares(
    q: str | None = Query(default=None, max_length=200),
    status_filter: str | None = Query(default=None, alias="status", pattern="^(candidate|archived|invalid|available)$"),
    quality: str | None = Query(default=None, pattern="^(4K|1080P|720P|未知)$"),
    evidence: str | None = Query(default=None, pattern="^(unverified|filename_hint|metadata_verified|playback_verified)$"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[dict]:
    statement = select(CloudDriveShare).order_by(CloudDriveShare.imported_at.desc())
    if status_filter:
        statement = statement.where(CloudDriveShare.status == status_filter)
    if quality:
        statement = statement.where(CloudDriveShare.quality_label == quality)
    if evidence:
        statement = statement.where(CloudDriveShare.quality_evidence == evidence)
    if q:
        pattern = f"%{q}%"
        statement = statement.where(or_(
            CloudDriveShare.title.ilike(pattern),
            CloudDriveShare.file_name.ilike(pattern),
            CloudDriveShare.share_id.ilike(pattern),
            CloudDriveShare.notes.ilike(pattern),
        ))
    return [_read(row) for row in db.scalars(statement.offset(offset).limit(limit)).all()]


@router.get("/summary")
def uc_share_summary(db: Session = Depends(get_db)) -> dict:
    total = db.scalar(select(func.count()).select_from(CloudDriveShare)) or 0
    status_rows = db.execute(
        select(CloudDriveShare.status, func.count()).group_by(CloudDriveShare.status)
    ).all()
    quality_rows = db.execute(
        select(CloudDriveShare.quality_label, func.count()).group_by(CloudDriveShare.quality_label)
    ).all()
    evidence_rows = db.execute(
        select(CloudDriveShare.quality_evidence, func.count()).group_by(CloudDriveShare.quality_evidence)
    ).all()
    by_status = {key: 0 for key in ("candidate", "available", "invalid", "archived")}
    by_quality = {key: 0 for key in ("4K", "1080P", "720P", "未知")}
    by_evidence = {key: 0 for key in ("unverified", "filename_hint", "metadata_verified", "playback_verified")}
    by_status.update(dict(status_rows))
    by_quality.update(dict(quality_rows))
    by_evidence.update(dict(evidence_rows))
    verified_4k = db.scalar(select(func.count()).select_from(CloudDriveShare).where(
        CloudDriveShare.quality_label == "4K",
        CloudDriveShare.quality_evidence.in_(("metadata_verified", "playback_verified")),
    )) or 0
    return {
        "total": total,
        "by_status": by_status,
        "by_quality": by_quality,
        "by_evidence": by_evidence,
        "verified_4k": verified_4k,
        "note": "文件名或标题中的 4K 仅是线索；只有元数据或播放验证才计入已验证 4K。",
    }


@router.patch("/{share_id}")
def update_uc_share(share_id: int, payload: UCShareUpdate, db: Session = Depends(get_db)) -> dict:
    row = db.get(CloudDriveShare, share_id)
    if row is None:
        raise HTTPException(status_code=404, detail="UC 分享记录不存在")
    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(row, key, value)
    db.commit()
    db.refresh(row)
    return _read(row)


@router.delete("/{share_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_uc_share(share_id: int, db: Session = Depends(get_db)) -> None:
    row = db.get(CloudDriveShare, share_id)
    if row is None:
        raise HTTPException(status_code=404, detail="UC 分享记录不存在")
    db.delete(row)
    db.commit()

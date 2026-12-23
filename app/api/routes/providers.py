"""Admin-managed, versioned JAR/Python provider artifact registry."""
from __future__ import annotations

import hashlib
import re
import shutil
import zipfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.dependencies import require_admin
from app.core.config import settings
from app.db import get_db
from app.models import ProviderArtifact, Source
from app.services.provider_runtime import PROTOCOL, ProviderManifest, ProviderRuntimeError, run_provider
from app.services.search_aggregator import normalize_items

router = APIRouter(
    prefix="/providers",
    tags=["资源站 Provider 管理"],
    dependencies=[Depends(require_admin)],
)
MAX_ARTIFACT_BYTES = 50 * 1024 * 1024
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
_ALLOWED_CAPABILITIES = {"search", "detail", "resolve"}


class ArtifactUpdate(BaseModel):
    enabled: bool


def _artifact_read(row: ProviderArtifact, source: Source | None = None) -> dict:
    return {
        "id": row.id,
        "source_id": row.source_id,
        "source_name": source.name if source else None,
        "source_status": source.status if source else None,
        "runtime": row.runtime,
        "version": row.version,
        "entry": row.entry,
        "sha256": row.sha256,
        "capabilities": row.capabilities,
        "timeout_seconds": row.timeout_seconds,
        "verified": row.verified,
        "enabled": row.enabled,
        "verification_message": row.verification_message,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


@router.get("")
def list_artifacts(db: Session = Depends(get_db)) -> list[dict]:
    rows = db.execute(
        select(ProviderArtifact, Source)
        .join(Source, Source.id == ProviderArtifact.source_id)
        .order_by(ProviderArtifact.created_at.desc())
    ).all()
    return [_artifact_read(artifact, source) for artifact, source in rows]


@router.post("/sources/{source_id}/artifacts/upload", status_code=status.HTTP_201_CREATED)
async def upload_artifact(
    source_id: int,
    runtime: Literal["jar", "python"] = Form(...),
    version: str = Form(..., min_length=1, max_length=40),
    capabilities: str = Form(default="search"),
    timeout_seconds: float = Form(default=12, ge=1, le=60),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> dict:
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="逻辑资源站不存在")
    if not _VERSION.fullmatch(version):
        raise HTTPException(status_code=422, detail="版本号只允许字母、数字、点、下划线和连字符")
    capability_list = sorted(set(part.strip() for part in capabilities.split(",") if part.strip()))
    if "search" not in capability_list or not set(capability_list) <= _ALLOWED_CAPABILITIES:
        raise HTTPException(status_code=422, detail="当前搜索插件必须声明 search，能力仅允许 search/detail/resolve")
    expected_suffix = ".jar" if runtime == "jar" else ".py"
    if Path(file.filename or "").suffix.lower() != expected_suffix:
        raise HTTPException(status_code=422, detail=f"{runtime} 产物必须是 {expected_suffix} 文件")
    if db.scalar(select(ProviderArtifact.id).where(
        ProviderArtifact.source_id == source_id,
        ProviderArtifact.runtime == runtime,
        ProviderArtifact.version == version,
    )):
        raise HTTPException(status_code=409, detail="该资源站的运行时版本已登记")

    root = Path(settings.providers_dir).resolve() / str(source_id) / runtime / version
    root.mkdir(parents=True, exist_ok=True)
    entry = "provider.jar" if runtime == "jar" else "provider.py"
    target = root / entry
    temporary = root / (entry + ".uploading")
    digest = hashlib.sha256()
    size = 0
    try:
        with temporary.open("wb") as output:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_ARTIFACT_BYTES:
                    raise HTTPException(status_code=413, detail="单个 Provider 文件不能超过 50 MiB")
                digest.update(chunk)
                output.write(chunk)
        if size == 0:
            raise HTTPException(status_code=422, detail="Provider 文件不能为空")
        if runtime == "jar":
            if not zipfile.is_zipfile(temporary):
                raise HTTPException(status_code=422, detail="JAR 文件不是有效的 ZIP/JAR 容器")
            with zipfile.ZipFile(temporary) as archive:
                if "META-INF/MANIFEST.MF" not in archive.namelist():
                    raise HTTPException(status_code=422, detail="JAR 缺少 META-INF/MANIFEST.MF")
        else:
            try:
                compile(temporary.read_bytes(), entry, "exec")
            except (SyntaxError, UnicodeDecodeError) as exc:
                raise HTTPException(status_code=422, detail=f"Python 文件语法错误：{exc}") from exc
        temporary.replace(target)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    row = ProviderArtifact(
        source_id=source_id,
        runtime=runtime,
        version=version,
        entry=entry,
        sha256=digest.hexdigest(),
        capabilities=capability_list,
        timeout_seconds=timeout_seconds,
        verified=False,
        enabled=False,
        verification_message="文件已上传，等待运行时协议验证。",
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        target.unlink(missing_ok=True)
        raise HTTPException(status_code=409, detail="登记期间版本冲突，请刷新后重试") from exc
    db.refresh(row)
    return _artifact_read(row, source)


@router.post("/{artifact_id}/verify")
async def verify_artifact(artifact_id: int, db: Session = Depends(get_db)) -> dict:
    row = db.get(ProviderArtifact, artifact_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider 产物不存在")
    source = db.get(Source, row.source_id)
    if source is None:
        raise HTTPException(status_code=404, detail="逻辑资源站不存在")
    plugin_dir = (
        Path(settings.providers_dir).resolve()
        / str(row.source_id) / row.runtime / row.version
    )
    manifest = ProviderManifest(
        plugin_id=f"source-{row.source_id}",
        runtime=row.runtime,
        entry=row.entry,
        capabilities=tuple(row.capabilities or ()),
        timeout_seconds=row.timeout_seconds,
    )
    try:
        if row.protocol != PROTOCOL:
            raise ProviderRuntimeError("Provider 协议版本与当前 MediaHub 不兼容")
        if row.runtime == "jar" and not shutil.which("java"):
            raise ProviderRuntimeError("当前容器没有 Java Runtime，JAR 产物无法验证")
        entry = (plugin_dir / row.entry).resolve()
        if plugin_dir not in entry.parents or not entry.is_file():
            raise ProviderRuntimeError("Provider 文件不存在或路径越界")
        digest = hashlib.sha256(entry.read_bytes()).hexdigest()
        if digest != row.sha256:
            raise ProviderRuntimeError("Provider 文件 SHA-256 与登记值不一致")
        data = await run_provider(
            manifest,
            plugin_dir,
            "search",
            {"keyword": "__mediahub_provider_check__", "page": 1, "media_type": "all"},
        )
        if not isinstance(data, dict) or not isinstance(data.get("items"), list):
            raise ProviderRuntimeError("协议验证失败：search 响应必须包含 items 数组")
        if len(data["items"]) > 200:
            raise ProviderRuntimeError("协议验证失败：单次响应最多 200 条")
        normalized = normalize_items(data, source.id, source.name, row.runtime)
        if len(normalized) != len(data["items"]):
            raise ProviderRuntimeError("协议验证失败：每条结果都必须包含有效 title 和 detail_id")
        row.verified = True
        row.verification_message = "JSONL 协议、request_id、search 响应结构和文件 SHA-256 验证通过。"
    except Exception as exc:
        row.verified = False
        row.enabled = False
        row.verification_message = str(exc)[:500]
    db.commit()
    db.refresh(row)
    if not row.verified:
        raise HTTPException(status_code=422, detail=row.verification_message)
    return _artifact_read(row, source)


@router.patch("/{artifact_id}")
def update_artifact(
    artifact_id: int, payload: ArtifactUpdate, db: Session = Depends(get_db)
) -> dict:
    row = db.get(ProviderArtifact, artifact_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Provider 产物不存在")
    if payload.enabled and not row.verified:
        raise HTTPException(status_code=409, detail="未通过运行时验证的产物不能启用")
    if payload.enabled:
        siblings = db.scalars(select(ProviderArtifact).where(
            ProviderArtifact.source_id == row.source_id,
            ProviderArtifact.runtime == row.runtime,
            ProviderArtifact.id != row.id,
        )).all()
        for sibling in siblings:
            sibling.enabled = False
    row.enabled = payload.enabled
    db.commit()
    db.refresh(row)
    return _artifact_read(row, db.get(Source, row.source_id))

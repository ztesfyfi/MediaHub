"""Movie detail and episode lookup through the selected provider runtime."""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import get_db
from app.models import ProviderArtifact, Source
from app.services.provider_runtime import PROTOCOL, ProviderManifest, ProviderRuntimeError, run_provider

router = APIRouter(prefix="/detail", tags=["影片详情与剧集"])


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_url(value) -> str | None:
    from urllib.parse import urlsplit

    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parsed = urlsplit(value.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None
        if parsed.username or parsed.password:
            return None
        _ = parsed.port
    except ValueError:
        return None
    return value.strip()


def _text(value, limit: int = 500) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:limit] or None


@router.get("")
async def get_detail(
    source_id: int = Query(ge=1),
    detail_id: str = Query(min_length=1, max_length=500),
    runtime: Literal["jar", "python"] = Query(...),
    db: Session = Depends(get_db),
) -> dict:
    row = db.execute(
        select(ProviderArtifact, Source)
        .join(Source, Source.id == ProviderArtifact.source_id)
        .where(
            ProviderArtifact.source_id == source_id,
            ProviderArtifact.runtime == runtime,
            ProviderArtifact.enabled.is_(True),
            ProviderArtifact.verified.is_(True),
            Source.enabled.is_(True),
            Source.status == "active",
        )
        .order_by(ProviderArtifact.updated_at.desc())
    ).first()
    if row is None:
        raise HTTPException(status_code=404, detail="没有找到该运行时已启用的资源站")
    artifact, source = row
    if artifact.protocol != PROTOCOL:
        raise HTTPException(status_code=409, detail="Provider 协议版本与当前 MediaHub 不兼容")
    detail_id = detail_id.strip()
    if not detail_id:
        raise HTTPException(status_code=422, detail="detail_id 不能为空")
    if "detail" not in (artifact.capabilities or []):
        raise HTTPException(status_code=409, detail="该 Provider 未声明 detail 能力")

    plugin_dir = (
        Path(settings.providers_dir).resolve()
        / str(source.id) / runtime / artifact.version
    )
    entry = (plugin_dir / artifact.entry).resolve()
    if plugin_dir not in entry.parents or not entry.is_file():
        raise HTTPException(status_code=422, detail="Provider 文件不存在或路径越界")
    if await asyncio.to_thread(_sha256, entry) != artifact.sha256:
        raise HTTPException(status_code=422, detail="Provider 文件 SHA-256 与登记值不一致")

    manifest = ProviderManifest(
        plugin_id=f"source-{source.id}",
        runtime=runtime,
        entry=artifact.entry,
        capabilities=tuple(artifact.capabilities or ()),
        timeout_seconds=artifact.timeout_seconds,
    )
    try:
        data = await run_provider(
            manifest, plugin_dir, "detail", {"detail_id": detail_id}
        )
    except ProviderRuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc
    if not isinstance(data, dict):
        raise HTTPException(status_code=502, detail="Provider detail 响应格式无效")

    raw_episodes = data.get("episodes", [])
    if not isinstance(raw_episodes, list) or len(raw_episodes) > 500:
        raise HTTPException(status_code=502, detail="Provider episodes 必须是最多 500 条的数组")
    episodes = []
    for raw in raw_episodes:
        if not isinstance(raw, dict):
            continue
        episode_id = _text(raw.get("detail_id") or raw.get("id"), 500)
        name = _text(raw.get("name") or raw.get("title"), 200)
        if not episode_id or not name:
            continue
        resource = raw.get("resource") if isinstance(raw.get("resource"), dict) else None
        if resource:
            share_url = _safe_url(resource.get("share_url"))
            resource = {
                "provider": _text(resource.get("provider"), 32),
                "share_url": share_url,
                "access_code": _text(resource.get("access_code"), 32),
                "quality": _text(resource.get("quality"), 24),
            }
            resource = {key: value for key, value in resource.items() if value is not None}
        episodes.append({
            "name": name,
            "detail_id": episode_id,
            "resource": resource,
        })
    return {
        "source_id": source.id,
        "source_name": source.name,
        "runtime": runtime,
        "title": _text(data.get("title"), 300),
        "year": data.get("year") if isinstance(data.get("year"), int) and not isinstance(data.get("year"), bool) and 1800 <= data.get("year") <= 2200 else None,
        "poster": _safe_url(data.get("poster")),
        "remarks": _text(data.get("remarks"), 200),
        "episodes": episodes,
    }

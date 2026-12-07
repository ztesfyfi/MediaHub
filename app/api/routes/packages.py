from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse

from app.api.dependencies import require_admin
from app.core.config import settings
from app.services.package_host import (
    PackageError, ingest_zip, list_packages, load_published_config,
    publish_version, resolve_package_file,
)

admin_router = APIRouter(
    prefix="/packages", tags=["本地配置包"],
    dependencies=[Depends(require_admin)],
)
public_router = APIRouter(prefix="/tvbox", tags=["TVBox 在线配置"])
STORAGE_ROOT = Path(settings.package_storage_dir)
PUBLIC_BASE_URL = settings.public_base_url.rstrip("/")


@admin_router.post("/upload")
async def upload_package(
    file: UploadFile = File(...),
    package_id: str | None = Form(default=None),
) -> dict[str, Any]:
    if not (file.filename or "").lower().endswith(".zip"):
        raise HTTPException(status_code=415, detail="请上传 ZIP 压缩包")
    try:
        return await ingest_zip(STORAGE_ROOT, file, package_id)
    except PackageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@admin_router.get("")
def packages_list() -> list[dict[str, Any]]:
    return list_packages(STORAGE_ROOT)


@admin_router.post("/{package_id}/publish")
def package_publish(package_id: str, payload: dict[str, str], request: Request) -> dict[str, Any]:
    version_id = payload.get("version_id", "")
    config_path = payload.get("config_path", "")
    try:
        result = publish_version(STORAGE_ROOT, package_id, version_id, config_path)\n        base = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")\n        result["public_url"] = base + result["config_url"]\n        return result
    except PackageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@admin_router.post("/{package_id}/rollback/{version_id}")
def package_rollback(package_id: str, version_id: str, request: Request) -> dict[str, Any]:
    try:
        packages = list_packages(STORAGE_ROOT)
        package = next((p for p in packages if p["package_id"] == package_id), None)
        if not package:
            raise PackageError("配置包不存在")
        version = next((v for v in package["versions"] if v["version_id"] == version_id and v.get("published")), None)
        if not version or not version.get("config_path"):
            raise PackageError("该版本尚未发布，不能回滚")
        result = publish_version(STORAGE_ROOT, package_id, version_id, version["config_path"])\n        base = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")\n        result["public_url"] = base + result["config_url"]\n        return result
    except PackageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@public_router.get("/{package_id}/config.json")
def public_config(package_id: str, request: Request) -> JSONResponse:
    try:
        data, _ = load_published_config(STORAGE_ROOT, package_id)
    except PackageError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    base = PUBLIC_BASE_URL or str(request.base_url).rstrip("/")
    # Convert package-local asset paths into absolute URLs usable by TVBox clients.
    def absolute(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: absolute(v) for k, v in value.items()}
        if isinstance(value, list):
            return [absolute(v) for v in value]
        if isinstance(value, str) and value.startswith(f"/tvbox/{package_id}/v/"):
            return base + value
        return value
    return JSONResponse(absolute(data), headers={"Cache-Control": "no-cache, no-store, must-revalidate"})


@public_router.get("/{package_id}/v/{version_id}/files/{relative_path:path}")
def public_package_file(package_id: str, version_id: str, relative_path: str) -> FileResponse:
    try:
        path = resolve_package_file(STORAGE_ROOT, package_id, version_id, relative_path)
    except PackageError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return FileResponse(path, headers={"Cache-Control": "public, max-age=3600", "X-Content-Type-Options": "nosniff"})

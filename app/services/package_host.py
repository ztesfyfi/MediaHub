import json
import os
import shutil
import stat
import uuid
import zipfile
from urllib.parse import unquote, urlsplit
from pathlib import Path, PurePosixPath
from typing import Any

from fastapi import UploadFile

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_EXPANDED_BYTES = 250 * 1024 * 1024
MAX_FILES = 2000
MAX_SINGLE_FILE = 30 * 1024 * 1024
MAX_RATIO = 200


class PackageError(ValueError):
    pass


def _safe_member(name: str) -> PurePosixPath:
    if "\x00" in name or "\\" in name:
        raise PackageError("ZIP 包含非法路径")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise PackageError("ZIP 包含越界路径")
    if path.parts and ":" in path.parts[0]:
        raise PackageError("ZIP 包含绝对盘符路径")
    return path


def _validate_package_id(package_id: str) -> None:
    if len(package_id) != 32 or any(c not in "0123456789abcdef" for c in package_id):
        raise PackageError("配置包 ID 无效")


def _load_manifest(root: Path) -> dict[str, Any]:
    path = root / "manifest.json"
    if not path.exists():
        return {"package_id": root.name, "display_name": "TVBox 配置包", "versions": [], "current_version": None}
    return json.loads(path.read_text("utf-8"))


def _save_manifest(root: Path, manifest: dict[str, Any]) -> None:
    temp = root / "manifest.json.tmp"
    temp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
    os.replace(temp, root / "manifest.json")


def _find_configs(version_dir: Path) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for path in sorted(version_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in {".json", ".txt"}:
            continue
        try:
            if path.stat().st_size > 1_000_000:
                continue
            data = json.loads(path.read_text("utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        relative = path.relative_to(version_dir).as_posix()
        if isinstance(data.get("sites"), list):
            candidates.append({
                "path": relative,
                "kind": "tvbox_config",
                "site_count": len(data["sites"]),
                "repository_count": 0,
                "local_repository_count": 0,
                "remote_repository_count": 0,
                "name": str(data.get("name") or path.stem)[:120],
                "fields": sorted(str(k) for k in data.keys()),
            })
            continue
        urls = data.get("urls")
        if isinstance(urls, list):
            local_count = 0
            remote_count = 0
            for item in urls:
                if not isinstance(item, dict) or not isinstance(item.get("url"), str):
                    continue
                parsed = urlsplit(item["url"].strip())
                if parsed.scheme in {"clan", "file"} and parsed.hostname in {"localhost", ""}:
                    local_count += 1
                elif parsed.scheme in {"http", "https"}:
                    remote_count += 1
            if local_count:
                candidates.append({
                    "path": relative,
                    "kind": "multi_repository_manifest",
                    "site_count": 0,
                    "repository_count": len(urls),
                    "local_repository_count": local_count,
                    "remote_repository_count": remote_count,
                    "name": str(data.get("name") or f"{path.stem}（多仓入口）")[:120],
                    "fields": sorted(str(k) for k in data.keys()),
                })
    candidates.sort(key=lambda item: (0 if item["kind"] == "multi_repository_manifest" else 1, item["path"]))
    return candidates


async def ingest_zip(storage_root: Path, upload: UploadFile, package_id: str | None = None) -> dict[str, Any]:
    raw_id = package_id or uuid.uuid4().hex
    if len(raw_id) != 32 or any(c not in "0123456789abcdef" for c in raw_id):
        raise PackageError("配置包 ID 无效")
    root = storage_root / raw_id
    root.mkdir(parents=True, exist_ok=True)
    manifest = _load_manifest(root)
    version_id = uuid.uuid4().hex[:12]
    versions_root = root / "versions"
    versions_root.mkdir(exist_ok=True)
    version_dir = versions_root / version_id
    version_dir.mkdir()
    archive_path = version_dir / "original.zip"
    total = 0
    unreadable_files: list[dict[str, str]] = []
    try:
        size = 0
        with archive_path.open("wb") as target:
            while chunk := await upload.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_ARCHIVE_BYTES:
                    raise PackageError("ZIP 压缩包超过 100 MB 限制")
                target.write(chunk)
        with zipfile.ZipFile(archive_path) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_FILES:
                raise PackageError("ZIP 文件数量超过 2000 个")
            for info in infos:
                member = _safe_member(info.filename.rstrip("/")) if info.filename.rstrip("/") else None
                if member is None:
                    continue
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise PackageError("ZIP 不允许包含符号链接")
                if info.flag_bits & 0x1:
                    raise PackageError("不支持加密 ZIP")
                if info.file_size > MAX_SINGLE_FILE:
                    raise PackageError(f"单个文件超过 30 MB：{info.filename}")
                if info.file_size and info.compress_size == 0:
                    raise PackageError("ZIP 压缩数据异常")
                if info.compress_size and info.file_size / info.compress_size > MAX_RATIO:
                    raise PackageError(f"文件压缩率异常：{info.filename}")
                total += info.file_size
                if total > MAX_EXPANDED_BYTES:
                    raise PackageError("解压后总大小超过 250 MB")
            seen_names: set[str] = set()
            for info in infos:
                if info.is_dir():
                    continue
                member = _safe_member(info.filename)
                normalized_name = member.as_posix()
                if normalized_name in seen_names:
                    raise PackageError(f"ZIP 包含重复文件路径：{normalized_name}")
                seen_names.add(normalized_name)
                destination = version_dir.joinpath(*member.parts)
                destination.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with archive.open(info) as source, destination.open("wb") as target:
                        shutil.copyfileobj(source, target, length=1024 * 1024)
                except (zipfile.BadZipFile, OSError, RuntimeError, EOFError):
                    destination.unlink(missing_ok=True)
                    unreadable_files.append({
                        "path": normalized_name,
                        "reason": "压缩包内该文件的数据损坏或无法读取",
                    })
        archive_path.unlink(missing_ok=True)
        configs = _find_configs(version_dir)
        if not configs:
            raise PackageError("ZIP 中没有找到可识别的 TVBox 主配置或多仓清单")
        record = {
            "version_id": version_id,
            "uploaded_at": __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat(),
            "archive_name": (upload.filename or "config.zip")[:180],
            "expanded_bytes": total,
            "file_count": sum(1 for p in version_dir.rglob("*") if p.is_file()),
            "configs": configs,
            "unreadable_files": unreadable_files,
            "warnings": [f"有 {len(unreadable_files)} 个文件读取失败，已跳过"] if unreadable_files else [],
            "conversion_mode": "full",
            "published": False,
        }
        manifest["versions"].append(record)
        manifest["package_id"] = raw_id
        manifest["display_name"] = manifest.get("display_name") or Path(upload.filename or "TVBox 配置包").stem[:120]
        _save_manifest(root, manifest)
        return {"package_id": raw_id, **record}
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError) as exc:
        shutil.rmtree(version_dir, ignore_errors=True)
        if not any(versions_root.iterdir()):
            shutil.rmtree(root, ignore_errors=True)
        raise PackageError("ZIP 格式无效、损坏或读取失败") from exc
    except Exception:
        shutil.rmtree(version_dir, ignore_errors=True)
        if not any(versions_root.iterdir()):
            shutil.rmtree(root, ignore_errors=True)
        raise
    finally:
        await upload.close()


def publish_version(storage_root: Path, package_id: str, version_id: str, config_path: str) -> dict[str, Any]:
    _validate_package_id(package_id)
    root = storage_root / package_id
    manifest = _load_manifest(root)
    version = next((v for v in manifest["versions"] if v["version_id"] == version_id), None)
    if not version:
        raise PackageError("配置包版本不存在")
    candidate = next((c for c in version["configs"] if c["path"] == config_path), None)
    if not candidate:
        raise PackageError("所选主配置不在识别到的配置列表中")
    manifest["current_version"] = version_id
    manifest["display_name"] = candidate["name"]
    version["published"] = True
    version["config_path"] = config_path
    _save_manifest(root, manifest)
    return {"package_id": package_id, "version_id": version_id, "config_url": f"/tvbox/{package_id}/config.json", "asset_base": f"/tvbox/{package_id}/v/{version_id}/files/"}


def _rewrite_reference(value: Any, version_dir: Path, config_dir: Path, package_id: str, version_id: str) -> Any:
    if isinstance(value, dict):
        return {k: _rewrite_reference(v, version_dir, config_dir, package_id, version_id) for k, v in value.items()}
    if isinstance(value, list):
        return [_rewrite_reference(v, version_dir, config_dir, package_id, version_id) for v in value]
    if not isinstance(value, str) or not value.strip():
        return value
    if value.startswith(("http://", "https://", "data:", "javascript:")):
        return value
    parts = value.split(";")
    reference = parts[0].strip()
    if not reference or reference.startswith("#"):
        return value

    parsed = urlsplit(reference)
    if parsed.scheme in {"clan", "file"}:
        if parsed.hostname not in {"localhost", ""}:
            return value
        reference = unquote(parsed.path).lstrip("/")
        if not reference:
            return value
    elif parsed.scheme:
        return value
    else:
        reference = unquote(reference).lstrip("/")

    try:
        base = version_dir.resolve()
        if parsed.scheme in {"clan", "file"}:
            candidate = (version_dir / reference).resolve()
        else:
            candidate = (config_dir / reference).resolve()
            candidate.relative_to(base)
            if not candidate.is_file():
                candidate = (version_dir / reference).resolve()
        candidate.relative_to(base)
    except (OSError, ValueError):
        return value
    if not candidate.is_file() and parsed.scheme not in {"clan", "file"}:
        return value
    relative = candidate.relative_to(version_dir.resolve()).as_posix()
    from urllib.parse import quote
    url = f"/tvbox/{package_id}/v/{version_id}/files/{quote(relative, safe='/')}"
    return ";".join([url, *parts[1:]]) if len(parts) > 1 else url


def load_published_config(storage_root: Path, package_id: str) -> tuple[dict[str, Any], Path]:
    _validate_package_id(package_id)
    root = storage_root / package_id
    manifest = _load_manifest(root)
    version_id = manifest.get("current_version")
    if not version_id:
        raise PackageError("配置包尚未发布")
    version = next((v for v in manifest["versions"] if v["version_id"] == version_id), None)
    if not version:
        raise PackageError("当前发布版本不存在")
    version_dir = root / "versions" / version_id
    config_path = version_dir / version["config_path"]
    try:
        config_path.resolve().relative_to(version_dir.resolve())
        data = json.loads(config_path.read_text("utf-8-sig"))
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        raise PackageError("在线配置文件无法读取") from exc
    rewritten = _rewrite_reference(data, version_dir, config_path.parent, package_id, version_id)
    return rewritten, version_dir


def resolve_package_file(storage_root: Path, package_id: str, version_id: str, relative_path: str) -> Path:
    _validate_package_id(package_id)
    if len(version_id) != 12 or any(c not in "0123456789abcdef" for c in version_id):
        raise PackageError("配置包版本 ID 无效")
    root = storage_root / package_id
    manifest = _load_manifest(root)
    version = next((v for v in manifest.get("versions", []) if v.get("version_id") == version_id and v.get("published")), None)
    if not version:
        raise PackageError("配置包版本不存在或尚未发布")
    version_dir = root / "versions" / version_id
    from urllib.parse import unquote
    clean = unquote(relative_path)
    member = _safe_member(clean)
    target = (version_dir / Path(*member.parts)).resolve()
    try:
        target.relative_to(version_dir.resolve())
    except ValueError as exc:
        raise PackageError("资源路径无效") from exc
    if not target.is_file():
        raise PackageError("资源文件不存在")
    return target


def list_packages(storage_root: Path) -> list[dict[str, Any]]:
    result = []
    storage_root.mkdir(parents=True, exist_ok=True)
    for root in storage_root.iterdir():
        if not root.is_dir() or len(root.name) != 32:
            continue
        try:
            manifest = _load_manifest(root)
            result.append({
                "package_id": root.name,
                "display_name": manifest.get("display_name"),
                "current_version": manifest.get("current_version"),
                "versions": manifest.get("versions", []),
            })
        except (OSError, ValueError, KeyError):
            continue
    return result

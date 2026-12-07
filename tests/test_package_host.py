import asyncio
import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi import UploadFile

from app.services.package_host import (
    PackageError, ingest_zip, load_published_config, publish_version,
    resolve_package_file, _safe_member,
)


def make_zip(entries: dict[str, bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, value in entries.items():
            archive.writestr(name, value)
    return output.getvalue()


def test_safe_member_rejects_zip_slip():
    with pytest.raises(PackageError):
        _safe_member("../outside.txt")
    with pytest.raises(PackageError):
        _safe_member("/etc/passwd")


def test_upload_publish_and_serve_local_assets(tmp_path: Path):
    config = {
        "spider": "spider/worker.jar;md5;abc123",
        "sites": [{"key": "demo", "name": "Demo", "type": 3, "api": "csp_Demo"}],
        "wallpaper": "assets/wallpaper.jpg",
    }
    archive = make_zip({
        "tvbox.json": json.dumps(config).encode(),
        "spider/worker.jar": b"jar-placeholder",
        "assets/wallpaper.jpg": b"image-placeholder",
    })
    upload = UploadFile(filename="bundle.zip", file=io.BytesIO(archive))
    result = asyncio.run(ingest_zip(tmp_path, upload))
    assert result["file_count"] == 3
    assert len(result["configs"]) == 1

    published = publish_version(
        tmp_path, result["package_id"], result["version_id"], "tvbox.json"
    )
    assert published["config_url"].endswith("/config.json")

    rewritten, _ = load_published_config(tmp_path, result["package_id"])
    assert rewritten["spider"].startswith(f"/tvbox/{result['package_id']}/v/{result['version_id']}/files/")
    assert rewritten["spider"].endswith(";md5;abc123")
    assert rewritten["wallpaper"].startswith(f"/tvbox/{result['package_id']}/v/{result['version_id']}/files/")
    assert resolve_package_file(tmp_path, result["package_id"], result["version_id"], "spider/worker.jar").read_bytes() == b"jar-placeholder"


def test_upload_rejects_zip_slip(tmp_path: Path):
    archive = make_zip({"../escape.txt": b"no"})
    upload = UploadFile(filename="bad.zip", file=io.BytesIO(archive))
    with pytest.raises(PackageError):
        asyncio.run(ingest_zip(tmp_path, upload))
    assert not (tmp_path.parent / "escape.txt").exists()

def test_upload_rejects_non_zip_content(tmp_path: Path):
    upload = UploadFile(filename="broken.zip", file=io.BytesIO(b"not a zip archive"))
    with pytest.raises(PackageError, match="ZIP 格式无效"):
        asyncio.run(ingest_zip(tmp_path, upload))

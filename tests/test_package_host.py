import asyncio
import io
import json
import zipfile
from urllib.parse import unquote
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


def test_full_multi_repository_manifest_rewrites_local_urls(tmp_path: Path):
    manifest = {
        "warningText": "test",
        "urls": [
            {"name": "本地仓库", "url": "clan://localhost/幸福年年/小米/api.json"},
            {"name": "外部仓库", "url": "https://example.com/tvbox.json"},
        ],
    }
    api = {"spider": "./spider.jar", "sites": [{"key": "demo", "name": "Demo", "type": 3, "api": "csp_Demo"}]}
    archive = make_zip({
        "幸福年年/xvsc.json": json.dumps(manifest, ensure_ascii=False).encode(),
        "幸福年年/小米/api.json": json.dumps(api, ensure_ascii=False).encode(),
        "幸福年年/小米/spider.jar": b"jar",
    })
    upload = UploadFile(filename="full-package.zip", file=io.BytesIO(archive))
    result = asyncio.run(ingest_zip(tmp_path, upload))
    selected = result["configs"][0]
    assert selected["kind"] == "multi_repository_manifest"
    assert selected["local_repository_count"] == 1
    assert selected["remote_repository_count"] == 1

    publish_version(tmp_path, result["package_id"], result["version_id"], selected["path"])
    rewritten, _ = load_published_config(tmp_path, result["package_id"])
    local_url = rewritten["urls"][0]["url"]
    assert local_url.startswith(f"/tvbox/{result['package_id']}/v/{result['version_id']}/files/")
    assert unquote(local_url).endswith("幸福年年/小米/api.json")
    assert rewritten["urls"][1]["url"] == "https://example.com/tvbox.json"


def test_upload_skips_corrupt_member_and_reports_it(tmp_path: Path):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("bundle/xvsc.json", json.dumps({
            "urls": [{"name": "repo", "url": "clan://localhost/bundle/repo/api.json"}]
        }))
        archive.writestr("bundle/repo/api.json", json.dumps({"sites": []}))
        archive.writestr("bundle/broken.bin", b"corrupt me")
        broken_offset = archive.getinfo("bundle/broken.bin").header_offset
    damaged = bytearray(output.getvalue())
    damaged[broken_offset:broken_offset + 4] = b"FAIL"
    upload = UploadFile(filename="partially-broken.zip", file=io.BytesIO(bytes(damaged)))
    result = asyncio.run(ingest_zip(tmp_path, upload))
    assert any(item["path"] == "bundle/broken.bin" for item in result["unreadable_files"])
    assert any(item["kind"] == "multi_repository_manifest" for item in result["configs"])

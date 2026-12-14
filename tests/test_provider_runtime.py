import json
import sys
from pathlib import Path

import pytest

from app.services.provider_runtime import (
    PROTOCOL,
    ProviderManifest,
    ProviderRuntimeError,
    load_manifest,
    run_provider,
)


def test_load_manifest_rejects_path_traversal(tmp_path: Path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "id": "bad.site",
        "runtime": "python",
        "entry": "../escape.py",
        "capabilities": ["search"],
    }))
    with pytest.raises(ProviderRuntimeError, match="插件目录内"):
        load_manifest(manifest)


@pytest.mark.asyncio
async def test_python_provider_uses_shared_jsonl_protocol(tmp_path: Path):
    script = tmp_path / "provider.py"
    script.write_text(
        "import json,sys\n"
        "req=json.loads(sys.stdin.readline())\n"
        f"print(json.dumps({{'protocol': {PROTOCOL!r}, "
        "'request_id': req['request_id'], 'ok': True, "
        "'data': {'items': [{'title': req['params']['keyword']}]}}}))\n"
    )
    manifest = ProviderManifest(
        plugin_id="test.site",
        runtime="python",
        entry="provider.py",
        capabilities=("search",),
        timeout_seconds=5,
    )
    result = await run_provider(
        manifest, tmp_path, "search", {"keyword": "测试影片"}
    )
    assert result["items"][0]["title"] == "测试影片"


@pytest.mark.asyncio
async def test_provider_capability_is_enforced(tmp_path: Path):
    manifest = ProviderManifest(
        plugin_id="test.site",
        runtime="python",
        entry="provider.py",
        capabilities=("search",),
    )
    with pytest.raises(ProviderRuntimeError, match="未声明"):
        await run_provider(manifest, tmp_path, "detail", {})


def test_manifest_requires_known_runtime(tmp_path: Path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps({
        "id": "test.site",
        "runtime": "node",
        "entry": "index.js",
        "capabilities": ["search"],
    }))
    with pytest.raises(ProviderRuntimeError, match="jar 或 python"):
        load_manifest(path)

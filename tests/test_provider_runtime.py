import json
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
        "response={'protocol': " + repr(PROTOCOL) + ", 'request_id': req['request_id'], "
        "'ok': True, 'data': {'items': [{'title': req['params']['keyword']}]}}\n"
        "print(json.dumps(response))\n"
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


@pytest.mark.asyncio
async def test_jar_provider_uses_shared_jsonl_protocol(tmp_path: Path):
    import shutil
    import subprocess

    if not all(shutil.which(command) for command in ("java", "javac", "jar")):
        pytest.skip("JDK is not installed")

    source = tmp_path / "Provider.java"
    source.write_text(
        """
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

public class Provider {
    public static void main(String[] args) throws Exception {
        BufferedReader reader = new BufferedReader(new InputStreamReader(System.in));
        String request = reader.readLine();
        Matcher matcher = Pattern.compile("\\\"request_id\\\"\\s*:\\s*\\\"([^\\\"]+)\\\"").matcher(request);
        if (!matcher.find()) throw new IllegalArgumentException("missing request_id");
        String id = matcher.group(1);
        System.out.println("{\\\"protocol\\\":\\\"mediahub-provider-v1\\\","
            + "\\\"request_id\\\":\\\"" + id + "\\\","
            + "\\\"ok\\\":true,\\\"data\\\":{\\\"items\\\":[{\\\"title\\\":\\\"jar-provider\\\"}]}}");
    }
}
""",
        encoding="utf-8",
    )
    classes = tmp_path / "classes"
    classes.mkdir()
    subprocess.run(["javac", "-d", str(classes), str(source)], check=True)
    jar_path = tmp_path / "provider.jar"
    subprocess.run([
        "jar", "--create", "--file", str(jar_path),
        "--main-class", "Provider", "-C", str(classes), ".",
    ], check=True)

    manifest = ProviderManifest(
        plugin_id="test.jar",
        runtime="jar",
        entry="provider.jar",
        capabilities=("search",),
        timeout_seconds=10,
    )
    result = await run_provider(manifest, tmp_path, "search", {"keyword": "测试影片"})
    assert result["items"][0]["title"] == "jar-provider"


@pytest.mark.asyncio
async def test_production_refuses_to_execute_provider_inside_api_process(monkeypatch, tmp_path: Path):
    from app.core.config import settings

    script = tmp_path / "provider.py"
    script.write_text("print('must-not-run')", encoding="utf-8")
    manifest = ProviderManifest(
        plugin_id="production.site",
        runtime="python",
        entry="provider.py",
        capabilities=("search",),
    )
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "provider_runner_url", "")
    monkeypatch.setattr(settings, "provider_runner_token", "")

    with pytest.raises(ProviderRuntimeError, match="未配置隔离 Provider Runner"):
        await run_provider(manifest, tmp_path, "search", {"keyword": "test"})

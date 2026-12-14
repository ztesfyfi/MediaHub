import asyncio
from pathlib import Path

import pytest

from app.services.provider_runtime import ProviderManifest
from app.services import provider_parallel


def target(site_id: str, runtime: str = "python") -> provider_parallel.ProviderTarget:
    return provider_parallel.ProviderTarget(
        site_id=site_id,
        manifest=ProviderManifest(
            plugin_id=site_id, runtime=runtime, entry="provider",
            capabilities=("search",), timeout_seconds=2,
        ),
        plugin_dir=Path("/tmp/providers") / site_id,
    )


@pytest.mark.asyncio
async def test_parallel_search_runs_both_stacks_and_deduplicates(monkeypatch):
    seen = []

    async def fake_run(manifest, plugin_dir, action, params):
        seen.append((manifest.runtime, params["keyword"]))
        await asyncio.sleep(0.01)
        return {"items": [{
            "title": "流浪地球2", "year": 2023, "media_type": "movie",
            "detail_id": "same-id", "remarks": "4K",
        }]}

    monkeypatch.setattr(provider_parallel, "run_provider", fake_run)
    result = await provider_parallel.search_providers_parallel(
        [target("java-site", "jar"), target("py-site", "python")],
        " 流浪地球2 ",
    )
    assert {runtime for runtime, _ in seen} == {"jar", "python"}
    assert len(result["items"]) == 1
    assert len(result["items"][0]["sources"]) == 2
    assert result["success_count"] == 2
    assert result["failed_count"] == 0


@pytest.mark.asyncio
async def test_one_runtime_failure_does_not_cancel_other(monkeypatch):
    async def fake_run(manifest, plugin_dir, action, params):
        if manifest.runtime == "jar":
            raise RuntimeError("java unavailable")
        return {"items": [{
            "title": "测试影片", "detail_id": "py-1", "media_type": "movie",
        }]}

    monkeypatch.setattr(provider_parallel, "run_provider", fake_run)
    result = await provider_parallel.search_providers_parallel(
        [target("java-site", "jar"), target("py-site", "python")],
        "测试影片",
    )
    assert result["success_count"] == 1
    assert result["failed_count"] == 1
    assert result["items"][0]["source_site_id"] == "py-site"


@pytest.mark.asyncio
async def test_disabled_and_unsupported_providers_are_not_called(monkeypatch):
    async def fail_if_called(*args, **kwargs):
        raise AssertionError("provider should not run")

    monkeypatch.setattr(provider_parallel, "run_provider", fail_if_called)
    disabled = provider_parallel.ProviderTarget(
        "disabled", target("disabled").manifest, Path("/tmp"), enabled=False
    )
    no_search = provider_parallel.ProviderTarget(
        "detail-only",
        ProviderManifest("detail-only", "python", "x.py", ("detail",)),
        Path("/tmp"),
    )
    result = await provider_parallel.search_providers_parallel(
        [disabled, no_search], "片名"
    )
    assert result["provider_count"] == 0
    assert result["items"] == []


def test_invalid_search_result_items_are_dropped():
    result = provider_parallel.normalize_search_items(
        "site", "python",
        {"items": [
            {"title": "有效", "detail_id": "1"},
            {"title": "", "detail_id": "2"},
            {"title": "缺少ID"},
            "bad",
        ]},
    )
    assert len(result) == 1
    assert result[0]["source_site_id"] == "site"

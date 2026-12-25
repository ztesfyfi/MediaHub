from app.services.tvbox_profiles import (
    LogicalSource,
    ProfileBuildError,
    RuntimeArtifact,
    build_tvbox_profile,
    validate_profile_is_single_runtime,
)


def artifact(runtime, *, verified=True, entry=None):
    return RuntimeArtifact(
        runtime=runtime,
        entry=entry or ("provider.jar" if runtime == "jar" else "provider.py"),
        version="1.0.0",
        sha256=f"sha-{runtime}",
        verified=verified,
        capabilities=("search", "detail"),
    )


def registry():
    return [
        LogicalSource("site-a", "站点 A", True, 100, (artifact("jar"), artifact("python"))),
        LogicalSource("site-b", "站点 B", True, 90, (artifact("jar"),)),
        LogicalSource("site-c", "站点 C", True, 80, (artifact("python"),)),
        LogicalSource("site-d", "未验证站点", True, 70, (artifact("jar", verified=False),)),
        LogicalSource("site-e", "已停用站点", False, 60, (artifact("jar"), artifact("python"))),
    ]


def test_java_profile_contains_only_verified_jars():
    profile = build_tvbox_profile(registry(), "jar")
    assert profile["runtime"] == "jar"
    assert [item["key"] for item in profile["sources"]] == ["site-a", "site-b"]
    validate_profile_is_single_runtime(profile, "jar")


def test_python_profile_contains_only_verified_python_entries():
    profile = build_tvbox_profile(registry(), "python")
    assert profile["runtime"] == "python"
    assert [item["key"] for item in profile["sources"]] == ["site-a", "site-c"]
    validate_profile_is_single_runtime(profile, "python")


def test_same_logical_registry_produces_separate_profiles():
    java = build_tvbox_profile(registry(), "jar")
    python = build_tvbox_profile(registry(), "python")
    assert java["sources"][0]["key"] == python["sources"][0]["key"]
    assert java["sources"][0]["entry"].endswith(".jar")
    assert python["sources"][0]["entry"].endswith(".py")


def test_newer_version_wins_by_semver_not_string_order():
    from app.services.tvbox_profiles import version_key

    assert version_key("1.10.0") > version_key("1.9.0")
    assert version_key("2.0.0") > version_key("1.99.99")

    sources = [
        LogicalSource(
            "site-a", "站点 A", True, 100,
            (
                RuntimeArtifact("jar", "provider.jar", "1.9.0", "sha-1", True, ("search",)),
                RuntimeArtifact("jar", "provider.jar", "1.10.0", "sha-2", True, ("search",)),
            ),
        )
    ]
    profile = build_tvbox_profile(sources, "jar")
    assert profile["sources"][0]["version"] == "1.10.0"


def test_unknown_runtime_is_rejected():
    try:
        build_tvbox_profile(registry(), "node")
    except ProfileBuildError:
        pass
    else:
        raise AssertionError("unsupported runtime accepted")


def test_duplicate_logical_source_ids_are_rejected():
    sources = registry()
    sources.append(sources[0])
    try:
        build_tvbox_profile(sources, "jar")
    except ProfileBuildError:
        pass
    else:
        raise AssertionError("duplicate IDs accepted")

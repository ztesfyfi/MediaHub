from app.services.quality import fingerprint_config_sites


def test_fingerprint_ignores_display_name_and_order():
    first = [
        {"name": "Provider A", "api": "https://www.example.com/api/", "api_kind": "url", "type": 0, "ext": None},
        {"name": "Provider B", "api": "https://other.example/api", "api_kind": "url", "type": 1, "ext": None},
    ]
    second = [
        {"name": "Renamed B", "api": "https://other.example/api/", "api_kind": "url", "type": 1, "ext": None},
        {"name": "Renamed A", "api": "https://example.com/api", "api_kind": "url", "type": 0, "ext": None},
    ]
    assert fingerprint_config_sites(first) == fingerprint_config_sites(second)


def test_fingerprint_empty_config_is_none():
    assert fingerprint_config_sites([]) is None

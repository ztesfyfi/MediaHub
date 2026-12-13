from app.services.quality import score_source


def test_direct_cms_api_can_be_preferred_after_nonempty_l2_search():
    score, tier = score_source({
        "status": "ok",
        "detected_type": "cms_json",
        "site_count": 0,
        "response_ms": 600,
        "searchable": True,
    })
    assert score == 85
    assert tier == "优选"

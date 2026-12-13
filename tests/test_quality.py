from app.services.quality import score_source

def test_preferred_requires_l2_search_and_real_site_data():
    score, tier = score_source({
        "status":"ok", "detected_type":"tvbox_config", "site_count":30,
        "response_ms":500, "searchable":True,
    })
    assert score == 100
    assert tier == "优选"

def test_unknown_searchability_does_not_enter_preferred_pool():
    score, tier = score_source({
        "status":"ok", "detected_type":"tvbox_config", "site_count":30,
        "response_ms":500,
    })
    assert score == 80
    assert tier == "观察"

def test_failed_source_is_rejected():
    score, tier = score_source({"status":"fail", "response_ms":9000, "site_count":0})
    assert tier == "淘汰"

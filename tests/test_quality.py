from app.services.quality import score_source

def test_preferred_requires_l2_search_and_real_site_data():
    score, tier = score_source({
        "status":"ok", "detected_type":"tvbox_config", "site_count":30,
        "response_ms":500, "searchable":True,
    })
    assert score == 95
    assert tier == "优选"

def test_unknown_searchability_does_not_enter_preferred_pool():
    score, tier = score_source({
        "status":"ok", "detected_type":"tvbox_config", "site_count":30,
        "response_ms":500,
    })
    assert score == 75
    assert tier == "观察"

def test_failed_source_is_rejected():
    score, tier = score_source({"status":"fail", "response_ms":9000, "site_count":0})
    assert tier == "淘汰"


def test_l1_failure_is_observed_not_permanently_rejected():
    score, tier = score_source({"level": "L1", "status": "fail", "response_ms": 9000})
    assert score == 0
    assert tier == "观察"


def test_l2_failure_remains_rejected():
    score, tier = score_source({"level": "L2", "status": "fail", "response_ms": 9000})
    assert score == 0
    assert tier == "淘汰"

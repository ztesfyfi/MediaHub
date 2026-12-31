from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Source, SourceCheck, utc_now
from app.services.quality import score_source
from app.services.site_endpoints import upsert_extracted_sites


def record_check(db: Session, source: Source, result: dict) -> None:
    """把检测结果写入 source_checks，并更新来源的评分、去重与生命周期状态。"""
    check = SourceCheck(
        source_id=source.id,
        level=result["level"],
        status=result["status"],
        http_status=result.get("http_status"),
        response_ms=result.get("response_ms"),
        site_count=result.get("site_count", 0),
        searchable=result.get("searchable"),
        detected_type=result.get("detected_type"),
        message=result.get("message"),
    )
    db.add(check)
    if result.get("sites"):
        # Manual and scheduled probes both feed the independent site node pool.
        upsert_extracted_sites(db, source, result["sites"])
    source.quality_score, source.quality_tier = score_source(result)
    source.content_fingerprint = result.get("content_fingerprint")
    source.duplicate_of = None
    if source.content_fingerprint:
        duplicate = db.scalar(
            select(Source)
            .where(Source.content_fingerprint == source.content_fingerprint, Source.id != source.id)
            .order_by(Source.id.asc())
            .limit(1)
        )
        if duplicate is not None:
            source.duplicate_of = duplicate.duplicate_of or duplicate.id
            source.quality_tier = "重复"
            if source.status != "disabled":
                source.status = "quarantined"
                source.enabled = False
    if source.quality_tier == "淘汰" and source.status != "disabled":
        source.status = "quarantined"
        source.enabled = False
    source.source_metadata = {
        **(source.source_metadata or {}),
        "last_quality": {
            "score": source.quality_score,
            "tier": source.quality_tier,
            "site_count": result.get("site_count", 0),
            "searchable": result.get("searchable"),
            "detected_type": result.get("detected_type"),
        },
    }
    source.last_checked_at = utc_now()
    source.last_check_level = result["level"]
    source.last_check_status = result["status"]
    # L1 失败先隔离但保留自动复检资格；L2 判定淘汰/重复则保持禁用。
    # 恢复可达后回到候选池，不自动提升为 active，正式发布仍需人工确认。
    if (
        result["status"] == "fail"
        and source.status != "disabled"
        and source.enabled
        and source.quality_tier not in {"淘汰", "重复"}
    ):
        if source.status != "quarantined":
            source.source_metadata = {
                **(source.source_metadata or {}),
                "quarantined_from": source.status,
            }
        source.status = "quarantined"
        source.enabled = True
    elif (
        result["status"] == "ok"
        and source.status == "quarantined"
        and source.quality_tier not in {"淘汰", "重复"}
    ):
        metadata = dict(source.source_metadata or {})
        previous_status = metadata.pop("quarantined_from", None)
        source.source_metadata = metadata
        if previous_status == "active" and source.quality_tier == "优选" and (source.quality_score or 0) >= 80:
            source.status = "active"
        else:
            source.status = "candidate"
        source.enabled = True
    db.commit()

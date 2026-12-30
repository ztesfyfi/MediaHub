"""批量检测的后台任务实现。

每个来源的处理进度会写入任务时间线与全局日志，管理页轮询任务接口即可看到
逐条处理过程；运维也可直接用 `docker logs` 查看同样的进度输出。
"""
from __future__ import annotations

import logging

from sqlalchemy import select

from app import db as db_module
from app.models import Source
from app.services.probe import probe_source
from app.services.source_check import record_check
from app.services.tasks import TaskRecord, tasks

logger = logging.getLogger("mediahub.task")


async def run_probe_all(task: TaskRecord, level: str, limit: int) -> None:
    tasks.start(task)
    try:
        with db_module.SessionLocal() as db:
            sources = list(
                db.scalars(
                    select(Source)
                    .where(Source.enabled.is_(True))
                    .order_by(Source.updated_at.desc())
                    .limit(limit)
                ).all()
            )
        task.total = len(sources)
        tasks.log(task, f"开始批量检测：等级 {level}，待检 {len(sources)} 条（上限 {limit}）")
        if not sources:
            tasks.finish(task, message="没有可检测的已启用来源")
            return

        for index, source in enumerate(sources, 1):
            result = await probe_source(source.url, level=level)
            applied = False
            with db_module.SessionLocal() as db:
                fresh = db.get(Source, source.id)
                # Do not let an in-flight probe overwrite a user's disable/edit action.
                if fresh is not None and fresh.enabled and fresh.updated_at == source.updated_at:
                    record_check(db, fresh, result)
                    applied = True
            task.processed = index
            if applied and result.get("status") == "ok":
                task.success += 1
            else:
                task.failed += 1
            detail = result.get("message", "")
            if not applied:
                detail = "检测期间来源已变更或停用，未覆盖人工修改"
            tasks.log(
                task,
                f"{index}/{task.total} {source.name} → {result.get('status')} "
                f"({result.get('response_ms')}ms) {detail}",
            )

        tasks.finish(task, message=f"完成：成功 {task.success} / 失败 {task.failed}")
    except Exception as exc:  # noqa: BLE001 - 后台任务需兜底避免静默失败
        logger.exception("批量检测任务异常")
        tasks.finish(task, status="failed", message=f"任务异常：{type(exc).__name__}")
    finally:
        try:
            checkpoint = db_module.checkpoint_sqlite("TRUNCATE")
            if checkpoint is not None:
                busy, log_pages, checkpointed = checkpoint
                logger.info(
                    "SQLite WAL checkpoint 完成：busy=%s，log_pages=%s，checkpointed=%s",
                    busy, log_pages, checkpointed,
                )
        except Exception:  # noqa: BLE001 - checkpoint 失败不能覆盖检测任务结果
            logger.exception("SQLite WAL checkpoint 失败")
        finally:
            tasks.release_source_pool()

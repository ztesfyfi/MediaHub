"""Lightweight in-process periodic L1 checks; SQLite persists each task."""
from __future__ import annotations

import asyncio
import logging

from app.core.config import settings
from app.services.probe_tasks import run_probe_all
from app.services.tasks import tasks

logger = logging.getLogger("mediahub.scheduler")


async def auto_probe_loop() -> None:
    if not settings.auto_probe_enabled:
        logger.info("自动 L1 检测已关闭")
        return

    interval = settings.auto_probe_interval_hours * 3600
    logger.info(
        "自动 L1 检测已启用：每 %s 小时，单次最多 %s 个来源",
        settings.auto_probe_interval_hours,
        settings.auto_probe_limit,
    )
    while True:
        await asyncio.sleep(interval)
        if any(
            task.kind == "auto-probe-L1" and task.status in {"pending", "running"}
            for task in tasks.list()
        ):
            logger.warning("上一次自动 L1 检测尚未结束，本轮跳过以避免任务重叠")
            continue
        task = tasks.create(kind="auto-probe-L1", total=0)
        tasks.log(task, f"定时 L1 检测启动：间隔 {settings.auto_probe_interval_hours} 小时")
        tasks.spawn(run_probe_all(task, "L1", settings.auto_probe_limit))

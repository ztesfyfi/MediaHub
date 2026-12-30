"""Lightweight in-process periodic L1 checks; SQLite persists each task."""
from __future__ import annotations

import asyncio
import logging

from app.core.config import settings
from app.services.probe_tasks import run_probe_all
from app.services.tasks import tasks

logger = logging.getLogger("mediahub.scheduler")

# 生产环境启动后延迟首跑时间，避免与数据库初始化/恢复竞争。
_STARTUP_DELAY_SECONDS = 30


async def _run_once_if_idle() -> None:
    if not tasks.try_acquire_source_pool():
        logger.warning("来源池正被其他检测或管理操作占用，本轮自动 L1 检测跳过")
        return
    try:
        task = tasks.create(kind="auto-probe-L1", total=0)
        tasks.log(task, f"定时 L1 检测启动：间隔 {settings.auto_probe_interval_hours} 小时")
        tasks.spawn(run_probe_all(task, "L1", settings.auto_probe_limit))
    except Exception:
        tasks.release_source_pool()
        raise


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
    # 生产环境启动后尽快跑一次，避免服务频繁重启时长期无检测结果。
    # 开发/测试环境保持纯周期运行，防止测试中触发真实网络请求。
    if settings.is_production:
        await asyncio.sleep(_STARTUP_DELAY_SECONDS)
        await _run_once_if_idle()
    while True:
        await asyncio.sleep(interval)
        await _run_once_if_idle()


async def site_endpoint_probe_loop() -> None:
    """Periodically retry extracted site nodes independently from source checks."""
    from app.db import SessionLocal
    from app.services.site_probe import probe_due_site_endpoints

    while True:
        await asyncio.sleep(60)
        try:
            with SessionLocal() as db:
                result = await probe_due_site_endpoints(db, limit=50)
            if result["processed"]:
                logger.info(
                    "站点节点复检完成：处理 %s，L1通过 %s，L2通过 %s",
                    result["processed"], result["l1_passed"], result["l2_passed"],
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("站点节点自动复检失败")
        await asyncio.sleep(15 * 60)

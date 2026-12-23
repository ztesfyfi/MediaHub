import logging

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.tasks import TaskManager, process_logs

H = {"X-Admin-Token": "test-token"}


def test_task_manager_tracks_progress_and_logs():
    manager = TaskManager()
    task = manager.create("probe-all", 0)
    manager.start(task)
    task.total = 2
    manager.log(task, "第一条")
    task.processed = 1
    task.success = 1
    manager.log(task, "第二条")
    task.processed = 2
    task.success = 2
    manager.finish(task, message="完成")

    assert manager.get(task.id) is task
    assert task.progress == 100.0
    data = task.to_dict()
    assert data["status"] == "done"
    assert data["processed"] == 2
    assert len(data["logs"]) == 2


def test_logs_endpoint_returns_recent_lines():
    settings.admin_token = "test-token"
    process_logs.emit(
        logging.LogRecord("mediahub.test", logging.INFO, __file__, 1, "处理进度测试", None, None)
    )
    client = TestClient(app)
    response = client.get("/api/v1/logs?limit=50", headers=H)
    assert response.status_code == 200
    body = response.json()
    assert body["count"] >= 1
    assert any("处理进度测试" in line for line in body["items"])


def test_scheduler_settings_endpoint_exposes_interval():
    settings.admin_token = "test-token"
    settings.auto_probe_enabled = True
    settings.auto_probe_interval_hours = 12
    settings.auto_probe_limit = 200
    client = TestClient(app)
    response = client.get("/api/v1/scheduler", headers=H)
    assert response.status_code == 200
    assert response.json() == {
        "enabled": True,
        "interval_hours": 12,
        "level": "L1",
        "limit": 200,
        "next_run": "interval after service startup; scheduler waits one full interval",
    }

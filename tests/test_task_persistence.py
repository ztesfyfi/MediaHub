from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app.db import Base
from app.models import TaskExecution  # noqa: F401 - register ORM table before create_all
from app.services.tasks import TaskManager


def test_task_state_and_logs_survive_manager_restart(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'tasks.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(
        db_module,
        "SessionLocal",
        sessionmaker(bind=engine, expire_on_commit=False, autoflush=False),
    )

    first_manager = TaskManager()
    task = first_manager.create("probe-all", total=3)
    first_manager.start(task)
    task.processed = 2
    task.success = 1
    task.failed = 1
    first_manager.log(task, "已检测 2/3")
    task_id = task.id

    restarted_manager = TaskManager()
    restarted_manager.restore()
    restored = restarted_manager.get(task_id)

    assert restored is not None
    assert restored.status == "failed"
    assert restored.processed == 2
    assert restored.success == 1
    assert restored.failed == 1
    assert restored.message == "服务重启，任务未完成；可重新执行"
    assert any("已检测 2/3" in line for line in restored.logs)
    assert any("服务重启" in line for line in restored.logs)
    engine.dispose()


def test_completed_task_is_restored_without_changing_result(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'completed.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr(
        db_module,
        "SessionLocal",
        sessionmaker(bind=engine, expire_on_commit=False, autoflush=False),
    )

    manager = TaskManager()
    task = manager.create("probe-all", total=1)
    manager.start(task)
    task.processed = 1
    task.success = 1
    manager.finish(task, message="完成")
    restored_manager = TaskManager()
    restored_manager.restore()
    restored = restored_manager.get(task.id)

    assert restored is not None
    assert restored.status == "done"
    assert restored.progress == 100.0
    assert restored.message == "完成"
    engine.dispose()



def test_task_logs_are_persisted_in_batches_and_flushed_on_finish(monkeypatch):
    manager = TaskManager()
    persisted = []
    monkeypatch.setattr(manager, "_persist", lambda task: persisted.append((task.status, list(task.logs))))
    monkeypatch.setattr(manager, "_trim_persisted", lambda: None)
    task = manager.create("probe-all", total=25)
    persisted.clear()
    manager.log(task, "first-log")
    assert len(persisted) == 1
    for index in range(19):
        manager.log(task, f"log-{index}")
    assert len(persisted) == 1
    manager.log(task, "batch-flush")
    assert len(persisted) == 2
    assert len(persisted[1][1]) == 21
    manager.log(task, "final-log")
    assert len(persisted) == 2
    manager.finish(task, message="done")
    assert len(persisted) == 3
    assert len(persisted[-1][1]) == 22

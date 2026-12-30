from app import db as db_module
from app.core.config import settings


def test_sqlite_busy_timeout_is_applied_to_each_connection():
    if not settings.database_url.startswith("sqlite"):
        return
    with db_module.engine.connect() as connection:
        timeout = connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
    assert timeout == 5000


def test_sqlite_session_commits_are_serialized_within_process():
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import Session, sessionmaker

    if not settings.database_url.startswith("sqlite"):
        return

    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
    )
    factory = sessionmaker(bind=engine, class_=Session)
    state_lock = threading.Lock()
    active = 0
    max_active = 0
    barrier = threading.Barrier(2)

    def track_commit(_session):
        nonlocal active, max_active
        with state_lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.05)

    def track_commit_end(_session):
        nonlocal active
        with state_lock:
            active -= 1

    event.listen(Session, "before_commit", track_commit)
    event.listen(Session, "after_commit", track_commit_end, insert=True)
    try:
        def commit_once():
            with factory() as db:
                barrier.wait(timeout=2)
                db.commit()

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: commit_once(), range(2)))
        assert max_active == 1
    finally:
        event.remove(Session, "before_commit", track_commit)
        event.remove(Session, "after_commit", track_commit_end)
        engine.dispose()

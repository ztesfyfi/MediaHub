from app import db as db_module
from app.core.config import settings


def test_sqlite_busy_timeout_is_applied_to_each_connection():
    if not settings.database_url.startswith("sqlite"):
        return
    with db_module.engine.connect() as connection:
        timeout = connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
    assert timeout == 5000

from app import db as db_module
import pytest
from pydantic import ValidationError

from app.core.config import Settings, settings


def test_sqlite_busy_timeout_is_applied_to_each_connection():
    if not settings.database_url.startswith("sqlite"):
        return
    with db_module.engine.connect() as connection:
        timeout = connection.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
    assert timeout == 5000



def test_admin_publish_and_runner_tokens_must_be_distinct():
    with pytest.raises(ValidationError):
        Settings(admin_token="same-secret", publish_token="same-secret")
    with pytest.raises(ValidationError):
        Settings(admin_token="admin-secret", provider_runner_token="admin-secret")

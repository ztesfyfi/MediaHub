"""Add individual RBAC users.

Revision ID: d1e5f7a9b203
Revises: c9d4e7a1b203
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "d1e5f7a9b203"
down_revision: Union[str, None] = "c9d4e7a1b203"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("admin_users"):
        op.create_table(
            "admin_users",
            sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
            sa.Column("username", sa.String(80), nullable=False, unique=True),
            sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
            sa.Column("role", sa.String(20), nullable=False, server_default="viewer"),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
    existing_indexes = {item["name"] for item in sa.inspect(bind).get_indexes("admin_users")}
    for name, columns in (
        ("ix_admin_users_username", ["username"]),
        ("ix_admin_users_role", ["role"]),
        ("ix_admin_users_is_active", ["is_active"]),
    ):
        if name not in existing_indexes:
            op.create_index(name, "admin_users", columns)


def downgrade() -> None:
    op.drop_table("admin_users")

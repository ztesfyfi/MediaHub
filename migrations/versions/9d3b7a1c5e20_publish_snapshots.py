"""Persist immutable TVBox publish snapshots.

Revision ID: 9d3b7a1c5e20
Revises: 7c4a9d21b6e0
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "9d3b7a1c5e20"
down_revision: Union[str, None] = "7c4a9d21b6e0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "publish_snapshots",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("version", sa.Integer(), nullable=False, unique=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("source_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("note", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_publish_snapshots_sha256", "publish_snapshots", ["sha256"])


def downgrade() -> None:
    op.drop_index("ix_publish_snapshots_sha256", table_name="publish_snapshots")
    op.drop_table("publish_snapshots")

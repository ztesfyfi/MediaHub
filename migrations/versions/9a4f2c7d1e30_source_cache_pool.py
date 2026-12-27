"""Add persistent source document cache pool.

Revision ID: 9a4f2c7d1e30
Revises: 7c4a9d21b6e0
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "9a4f2c7d1e30"
down_revision: Union[str, None] = "7c4a9d21b6e0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "source_caches",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("source_id", sa.Integer(), sa.ForeignKey("sources.id", ondelete="CASCADE"), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("cache_path", sa.Text(), nullable=False),
        sa.Column("content_length", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("content_type", sa.String(200), nullable=True),
        sa.Column("etag", sa.String(500), nullable=True),
        sa.Column("last_modified", sa.String(200), nullable=True),
        sa.Column("final_url", sa.Text(), nullable=True),
        sa.Column("fetched_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_remote_status", sa.String(20), nullable=False, server_default="ok"),
        sa.Column("last_error", sa.String(500), nullable=True),
        sa.UniqueConstraint("source_id", name="uq_source_caches_source_id"),
    )
    op.create_index("ix_source_caches_source_id", "source_caches", ["source_id"])
    op.create_index("ix_source_caches_content_sha256", "source_caches", ["content_sha256"])
    op.create_index("ix_source_caches_last_remote_status", "source_caches", ["last_remote_status"])


def downgrade() -> None:
    op.drop_table("source_caches")

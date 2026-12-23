"""Create the UC share inventory table.

Revision ID: 7c4a9d21b6e0
Revises: 2b7c1d9a4e60
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "7c4a9d21b6e0"
down_revision: Union[str, None] = "2b7c1d9a4e60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "cloud_drive_shares",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("provider_code", sa.String(16), nullable=False, server_default="uc"),
        sa.Column("share_url", sa.Text(), nullable=False),
        sa.Column("share_id", sa.String(160), nullable=False),
        sa.Column("title", sa.String(300), nullable=True),
        sa.Column("file_name", sa.String(500), nullable=True),
        sa.Column("file_size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("quality_label", sa.String(24), nullable=False, server_default="未知"),
        sa.Column("quality_evidence", sa.String(32), nullable=False, server_default="unverified"),
        sa.Column("status", sa.String(20), nullable=False, server_default="candidate"),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("imported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("share_url", name="uq_cloud_drive_shares_share_url"),
    )
    for column in ("provider_code", "share_id", "title", "quality_label", "quality_evidence", "status"):
        op.create_index(f"ix_cloud_drive_shares_{column}", "cloud_drive_shares", [column])


def downgrade() -> None:
    op.drop_table("cloud_drive_shares")

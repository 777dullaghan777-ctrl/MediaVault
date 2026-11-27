"""Add media metadata fields (rating, logo, backdrop, screenshots) and persistent import state tables.

Revision ID: 0002_import_state_and_metadata
Revises: 0001_initial_schema
Create Date: 2026-11-13
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_import_state_and_metadata"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("media_items") as batch_op:
        batch_op.add_column(sa.Column("rating", sa.Float(), nullable=True))
        batch_op.add_column(sa.Column("logo_url", sa.String(length=2000), nullable=True))
        batch_op.add_column(sa.Column("backdrop_url", sa.String(length=2000), nullable=True))
        batch_op.add_column(sa.Column("screenshots_json", sa.Text(), nullable=True))
        batch_op.create_index(op.f("ix_media_items_rating"), ["rating"], unique=False)

    op.create_table(
        "import_jobs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("page_size", sa.Integer(), nullable=False),
        sa.Column("max_items", sa.Integer(), nullable=False),
        sa.Column("max_pages", sa.Integer(), nullable=False),
        sa.Column("checkpoint_page", sa.Integer(), nullable=False),
        sa.Column("checkpoint_page_size", sa.Integer(), nullable=False),
        sa.Column("checkpoint_token", sa.String(length=500), nullable=True),
        sa.Column("pages_fetched", sa.Integer(), nullable=False),
        sa.Column("retries", sa.Integer(), nullable=False),
        sa.Column("items_seen", sa.Integer(), nullable=False),
        sa.Column("items_imported", sa.Integer(), nullable=False),
        sa.Column("items_existing", sa.Integer(), nullable=False),
        sa.Column("items_skipped", sa.Integer(), nullable=False),
        sa.Column("items_failed", sa.Integer(), nullable=False),
        sa.Column("errors_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_import_jobs_source"), "import_jobs", ["source"], unique=False)
    op.create_index(op.f("ix_import_jobs_status"), "import_jobs", ["status"], unique=False)

    op.create_table(
        "sync_cursors",
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("last_synced_at", sa.DateTime(), nullable=True),
        sa.Column("cursor_token", sa.String(length=500), nullable=True),
        sa.Column("last_page", sa.Integer(), nullable=True),
        sa.Column("completeness", sa.String(length=32), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("source"),
    )

    op.create_table(
        "sync_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=True),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("items_seen", sa.Integer(), nullable=False),
        sa.Column("items_imported", sa.Integer(), nullable=False),
        sa.Column("items_existing", sa.Integer(), nullable=False),
        sa.Column("items_skipped", sa.Integer(), nullable=False),
        sa.Column("items_failed", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_sync_history_job_id"), "sync_history", ["job_id"], unique=False)
    op.create_index(op.f("ix_sync_history_source"), "sync_history", ["source"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_sync_history_source"), table_name="sync_history")
    op.drop_index(op.f("ix_sync_history_job_id"), table_name="sync_history")
    op.drop_table("sync_history")
    op.drop_table("sync_cursors")
    op.drop_index(op.f("ix_import_jobs_status"), table_name="import_jobs")
    op.drop_index(op.f("ix_import_jobs_source"), table_name="import_jobs")
    op.drop_table("import_jobs")
    with op.batch_alter_table("media_items") as batch_op:
        batch_op.drop_index(op.f("ix_media_items_rating"))
        batch_op.drop_column("screenshots_json")
        batch_op.drop_column("backdrop_url")
        batch_op.drop_column("logo_url")
        batch_op.drop_column("rating")

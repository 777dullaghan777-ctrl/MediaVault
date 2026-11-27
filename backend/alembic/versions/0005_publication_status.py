"""Add media_items.publication_status for manga/comic completion filtering.

Revision ID: 0005_publication_status
Revises: 0004_user_rating
Create Date: 2026-11-23
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005_publication_status"
down_revision: Union[str, None] = "0004_user_rating"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("media_items") as batch_op:
        batch_op.add_column(sa.Column("publication_status", sa.String(length=32), nullable=True))
    op.create_index(
        op.f("ix_media_items_publication_status"),
        "media_items",
        ["publication_status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_media_items_publication_status"), table_name="media_items")
    with op.batch_alter_table("media_items") as batch_op:
        batch_op.drop_column("publication_status")

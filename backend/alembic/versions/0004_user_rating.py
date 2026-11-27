"""Add user_library.user_rating (0-10) and default existing watched/played to 5.

Revision ID: 0004_user_rating
Revises: 0003_alt_titles_and_merge_anime
Create Date: 2026-11-17
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_user_rating"
down_revision: Union[str, None] = "0003_alt_titles_and_merge_anime"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("user_library") as batch_op:
        batch_op.add_column(sa.Column("user_rating", sa.Integer(), nullable=True))

    conn = op.get_bind()
    conn.execute(
        sa.text(
            "UPDATE user_library SET user_rating = 5 "
            "WHERE status IN ('watched', 'played') AND user_rating IS NULL"
        )
    )


def downgrade() -> None:
    with op.batch_alter_table("user_library") as batch_op:
        batch_op.drop_column("user_rating")

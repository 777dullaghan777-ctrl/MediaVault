"""Add media_items.alt_titles and merge anime category into animation.

Revision ID: 0003_alt_titles_and_merge_anime
Revises: 0002_import_state_and_metadata
Create Date: 2026-11-15
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_alt_titles_and_merge_anime"
down_revision: Union[str, None] = "0002_import_state_and_metadata"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("media_items") as batch_op:
        batch_op.add_column(sa.Column("alt_titles", sa.Text(), nullable=True))

    conn = op.get_bind()
    anime_row = conn.execute(
        sa.text("SELECT id FROM categories WHERE code = 'anime'")
    ).fetchone()
    anim_row = conn.execute(
        sa.text("SELECT id FROM categories WHERE code = 'animation'")
    ).fetchone()

    if anim_row is not None:
        anim_id = int(anim_row[0])
        conn.execute(
            sa.text("UPDATE categories SET name_ru = :name WHERE id = :id"),
            {"name": "Аниме и мультфильмы", "id": anim_id},
        )
        if anime_row is not None:
            anime_id = int(anime_row[0])
            anime_items = conn.execute(
                sa.text(
                    "SELECT id, external_source, external_id FROM media_items WHERE category_id = :cid"
                ),
                {"cid": anime_id},
            ).fetchall()
            for item_id, ext_src, ext_id in anime_items:
                dup = None
                if ext_src is not None and ext_id is not None:
                    dup = conn.execute(
                        sa.text(
                            "SELECT id FROM media_items "
                            "WHERE category_id = :cid AND external_source = :src AND external_id = :eid"
                        ),
                        {"cid": anim_id, "src": ext_src, "eid": ext_id},
                    ).fetchone()
                if dup is not None:
                    dup_id = int(dup[0])
                    lib_src = conn.execute(
                        sa.text("SELECT status, is_favorite, personal_note FROM user_library WHERE media_id = :mid"),
                        {"mid": item_id},
                    ).fetchone()
                    if lib_src is not None:
                        lib_dst = conn.execute(
                            sa.text("SELECT media_id FROM user_library WHERE media_id = :mid"),
                            {"mid": dup_id},
                        ).fetchone()
                        if lib_dst is None:
                            conn.execute(
                                sa.text("UPDATE user_library SET media_id = :dst WHERE media_id = :src"),
                                {"dst": dup_id, "src": item_id},
                            )
                        else:
                            conn.execute(
                                sa.text("DELETE FROM user_library WHERE media_id = :mid"),
                                {"mid": item_id},
                            )
                    conn.execute(
                        sa.text("DELETE FROM media_items WHERE id = :mid"),
                        {"mid": item_id},
                    )
                else:
                    conn.execute(
                        sa.text("UPDATE media_items SET category_id = :dst WHERE id = :mid"),
                        {"dst": anim_id, "mid": item_id},
                    )


def downgrade() -> None:
    with op.batch_alter_table("media_items") as batch_op:
        batch_op.drop_column("alt_titles")

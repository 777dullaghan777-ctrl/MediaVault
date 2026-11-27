"""Baseline MediaVault v1 schema: categories, media_items, user_library.
Revises:
Create Date: 2026-11-12

Baseline MediaVault v1 schema: categories, media_items, user_library.

The user-owned library fields (status, is_favorite, personal_note) live in a
separate table so that they can never be written by metadata code paths.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "categories",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name_ru", sa.String(length=80), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_categories_code"), "categories", ["code"], unique=True)

    op.create_table(
        "media_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.Column("title_ru", sa.String(length=500), nullable=False),
        sa.Column("title_original", sa.String(length=500), nullable=True),
        sa.Column("title_en", sa.String(length=500), nullable=True),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("release_date", sa.Date(), nullable=True),
        sa.Column("release_year", sa.Integer(), nullable=True),
        sa.Column("image_url", sa.String(length=2000), nullable=True),
        sa.Column("source_format", sa.String(length=32), nullable=True),
        sa.Column("external_source", sa.String(length=32), nullable=True),
        sa.Column("external_id", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["category_id"], ["categories.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "category_id", "external_source", "external_id", name="uq_media_source_id"
        ),
    )
    op.create_index(op.f("ix_media_items_title_ru"), "media_items", ["title_ru"], unique=False)
    op.create_index(
        op.f("ix_media_items_category_id"), "media_items", ["category_id"], unique=False
    )
    op.create_index(
        op.f("ix_media_items_release_date"), "media_items", ["release_date"], unique=False
    )
    op.create_index(
        op.f("ix_media_items_release_year"), "media_items", ["release_year"], unique=False
    )

    op.create_table(
        "user_library",
        sa.Column("media_id", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column("is_favorite", sa.Boolean(), nullable=False),
        sa.Column("personal_note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["media_id"], ["media_items.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("media_id"),
    )
    op.create_index(op.f("ix_user_library_status"), "user_library", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_user_library_status"), table_name="user_library")
    op.drop_table("user_library")
    op.drop_index(op.f("ix_media_items_release_year"), table_name="media_items")
    op.drop_index(op.f("ix_media_items_release_date"), table_name="media_items")
    op.drop_index(op.f("ix_media_items_category_id"), table_name="media_items")
    op.drop_index(op.f("ix_media_items_title_ru"), table_name="media_items")
    op.drop_table("media_items")
    op.drop_index(op.f("ix_categories_code"), table_name="categories")
    op.drop_table("categories")

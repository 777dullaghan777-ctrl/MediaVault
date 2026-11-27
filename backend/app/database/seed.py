"""Idempotent seed of the fixed v1 category set."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import Category

# (code, name_ru) in display order.
CATEGORY_SEED: tuple[tuple[str, str], ...] = (
    ("game", "Игры"),
    ("anime", "Аниме"),
    ("series", "Сериалы"),
    ("movie", "Фильмы"),
    ("animation", "Аниме и мультфильмы"),
    ("manga", "Манга"),
)


def seed_categories(db: Session) -> None:
    """Insert any missing category rows; never overwrite existing ones."""
    existing = set(db.scalars(select(Category.code)))
    for sort_order, (code, name_ru) in enumerate(CATEGORY_SEED, start=1):
        if code in existing:
            continue
        db.add(Category(code=code, name_ru=name_ru, sort_order=sort_order))
    db.commit()

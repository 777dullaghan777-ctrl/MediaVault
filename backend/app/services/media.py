"""Business logic for media items and user library entries."""

from __future__ import annotations

import json
from datetime import date, datetime
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import and_, not_
from sqlalchemy import asc as sa_asc
from sqlalchemy import desc as sa_desc
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.database.models import Category, CategoryCode, LibraryEntry, LibraryStatus, MediaItem
from app.schemas.media import (
    CatalogStatsResponse,
    LibraryEntryRead,
    LibraryEntryUpdate,
    MediaItemCreate,
    MediaItemRead,
)

# --- classification rules ---------------------------------------------------

# A full-length anime feature is classified into "animation", not "anime".
ANIME_MOVIE_SOURCE_FORMAT = "anime_movie"
ANIMATION_CATEGORY_CODE = CategoryCode.ANIMATION

# --- sorting ----------------------------------------------------------------

SORTABLE_COLUMNS = {
    "created_at": MediaItem.created_at,
    "updated_at": MediaItem.updated_at,
    "release_date": MediaItem.release_date,
    "release_year": MediaItem.release_year,
    "rating": MediaItem.rating,
    "title_ru": MediaItem.title_ru,
    "title_original": MediaItem.title_original,
}
NULLS_LAST_COLUMNS = frozenset({"release_date", "release_year", "rating", "title_original"})
DEFAULT_SORT_FIELD = "created_at"
DEFAULT_SORT_ORDER = "desc"


# --- serialization helpers --------------------------------------------------


def _parse_screenshots(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(url) for url in parsed if isinstance(url, str) and url]


def _dump_screenshots(urls: list) -> str | None:
    if not urls:
        return None
    return json.dumps([str(u) for u in urls], ensure_ascii=False)


def library_entry_to_read(entry: LibraryEntry | None, media_id: int) -> LibraryEntryRead:
    if entry is None:
        return LibraryEntryRead(
            media_id=media_id,
            status=None,
            user_rating=None,
            is_favorite=False,
            personal_note=None,
        )
    return LibraryEntryRead(
        media_id=entry.media_id,
        status=entry.status,  # type: ignore[arg_type]
        user_rating=entry.user_rating,
        is_favorite=entry.is_favorite,
        personal_note=entry.personal_note,
    )


def media_item_to_read(item: MediaItem) -> MediaItemRead:
    return MediaItemRead(
        id=item.id,
        category=item.category.code,
        title_ru=item.title_ru,
        title_original=item.title_original,
        title_en=item.title_en,
        description=item.description,
        release_date=item.release_date,
        release_year=item.release_year,
        image_url=item.image_url,
        rating=item.rating,
        logo_url=item.logo_url,
        backdrop_url=item.backdrop_url,
        screenshots=_parse_screenshots(item.screenshots_json),
        source_format=item.source_format,
        publication_status=item.publication_status,
        external_source=item.external_source,
        external_id=item.external_id,
        created_at=item.created_at,
        updated_at=item.updated_at,
        library=library_entry_to_read(item.library, item.id),
    )


# --- media ------------------------------------------------------------------


def resolve_category(db: Session, payload: MediaItemCreate) -> Category:
    """Resolve the effective category for a create payload.

    Enforces the v1 classification rule: a full-length anime feature
    (``source_format == "anime_movie"``) always belongs to ``animation``.
    """
    code: str = CategoryCode(payload.category).value
    if payload.source_format == ANIME_MOVIE_SOURCE_FORMAT:
        code = ANIMATION_CATEGORY_CODE.value
    category = db.scalar(select(Category).where(Category.code == code))
    if category is None:  # pragma: no cover - seed guarantees the five codes
        raise HTTPException(status_code=422, detail=f"Unknown category: {code}")
    return category


def create_media(db: Session, payload: MediaItemCreate) -> MediaItem:
    category = resolve_category(db, payload)

    release_year = payload.release_year
    if release_year is None and payload.release_date is not None:
        release_year = payload.release_date.year

    item = MediaItem(
        category_id=category.id,
        title_ru=payload.title_ru,
        title_original=payload.title_original,
        title_en=payload.title_en,
        alt_titles=payload.alt_titles,
        description=payload.description,
        release_date=payload.release_date,
        release_year=release_year,
        image_url=str(payload.image_url) if payload.image_url is not None else None,
        rating=payload.rating,
        logo_url=str(payload.logo_url) if payload.logo_url is not None else None,
        backdrop_url=str(payload.backdrop_url) if payload.backdrop_url is not None else None,
        screenshots_json=_dump_screenshots(payload.screenshots),
        source_format=payload.source_format,
        publication_status=payload.publication_status,
        external_source=payload.external_source,
        external_id=payload.external_id,
    )
    db.add(item)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                "A media item with the same external_source/external_id already "
                "exists in this category."
            ),
        )
    db.refresh(item)
    return item


def upsert_imported_media(
    db: Session, payload: MediaItemCreate
) -> tuple[MediaItem, Literal["created", "existing"]]:
    """Insert a new media item or update importable metadata of an existing one.

    User-owned fields in ``user_library`` (status, is_favorite, personal_note)
    are never touched by this path.
    """
    if payload.external_source and payload.external_id:
        category = resolve_category(db, payload)
        existing = db.scalar(
            select(MediaItem).where(
                MediaItem.category_id == category.id,
                MediaItem.external_source == payload.external_source,
                MediaItem.external_id == payload.external_id,
            )
        )
        if existing is not None:
            if payload.title_ru:
                existing.title_ru = payload.title_ru
            if payload.title_original is not None:
                existing.title_original = payload.title_original
            if payload.title_en is not None:
                existing.title_en = payload.title_en
            if payload.alt_titles is not None:
                existing.alt_titles = payload.alt_titles
            if payload.description is not None:
                existing.description = payload.description
            if payload.release_date is not None:
                existing.release_date = payload.release_date
            release_year = payload.release_year
            if release_year is None and payload.release_date is not None:
                release_year = payload.release_date.year
            if release_year is not None:
                existing.release_year = release_year
            if payload.image_url is not None:
                existing.image_url = str(payload.image_url)
            if payload.rating is not None:
                existing.rating = payload.rating
            if payload.logo_url is not None:
                existing.logo_url = str(payload.logo_url)
            if payload.backdrop_url is not None:
                existing.backdrop_url = str(payload.backdrop_url)
            if payload.screenshots:
                existing.screenshots_json = _dump_screenshots(payload.screenshots)
            if payload.source_format is not None:
                existing.source_format = payload.source_format
            if payload.publication_status is not None:
                existing.publication_status = payload.publication_status
            existing.updated_at = datetime.utcnow()
            db.commit()
            db.refresh(existing)
            return existing, "existing"

    try:
        created = create_media(db, payload)
        return created, "created"
    except HTTPException as exc:
        if exc.status_code == 409 and payload.external_source and payload.external_id:
            category = resolve_category(db, payload)
            existing = db.scalar(
                select(MediaItem).where(
                    MediaItem.category_id == category.id,
                    MediaItem.external_source == payload.external_source,
                    MediaItem.external_id == payload.external_id,
                )
            )
            if existing is not None:
                return existing, "existing"
        raise


def get_media(db: Session, media_id: int) -> MediaItem:
    item = db.scalar(
        select(MediaItem)
        .options(selectinload(MediaItem.library))
        .where(MediaItem.id == media_id)
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Media item not found")
    return item


def list_media(
    db: Session,
    *,
    q: str | None = None,
    category: CategoryCode | None = None,
    status: str | None = None,
    is_favorite: bool | None = None,
    include_archived: bool = False,
    year: int | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    release_state: str | None = None,
    publication_status: str | None = None,
    source_format: str | None = None,
    sort: str = DEFAULT_SORT_FIELD,
    order: str = DEFAULT_SORT_ORDER,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[MediaItem], int]:
    """Server-side search, category/status filter, deterministic sort and pagination.

    Returns (items, total) where total is the number of matching rows
    regardless of pagination.
    """
    direction = sa_desc if order == "desc" else sa_asc

    stmt = select(MediaItem).join(MediaItem.category)
    if status is not None or is_favorite is not None or not include_archived:
        stmt = stmt.outerjoin(MediaItem.library)

    needle = (q or "").strip()
    if needle:
        stmt = stmt.where(
            or_(
                func.norm_match(MediaItem.title_ru, needle),
                func.norm_match(MediaItem.title_original, needle),
                func.norm_match(MediaItem.title_en, needle),
                func.norm_match(MediaItem.alt_titles, needle),
            )
        )

    if category is not None:
        stmt = stmt.where(Category.code == category.value)

    if status is not None:
        if status == "no_status":
            stmt = stmt.where(LibraryEntry.status.is_(None))
        else:
            stmt = stmt.where(LibraryEntry.status == status)
    elif not include_archived:
        stmt = stmt.where(
            or_(
                LibraryEntry.status.is_(None),
                LibraryEntry.status != LibraryStatus.NOT_WANTED.value,
            )
        )

    if is_favorite is True:
        stmt = stmt.where(LibraryEntry.is_favorite.is_(True))
    elif is_favorite is False:
        stmt = stmt.where(
            or_(LibraryEntry.is_favorite.is_(False), LibraryEntry.is_favorite.is_(None))
        )

    if year is not None:
        stmt = stmt.where(MediaItem.release_year == year)
    if year_from is not None:
        stmt = stmt.where(MediaItem.release_year >= year_from)
    if year_to is not None:
        stmt = stmt.where(MediaItem.release_year <= year_to)

    if release_state in ("released", "unreleased"):
        today = date.today()
        current_year = today.year
        unreleased_expr = or_(
            and_(MediaItem.release_date.is_(None), MediaItem.release_year.is_(None)),
            MediaItem.release_date > today,
            MediaItem.release_year > current_year,
            and_(
                MediaItem.release_year >= current_year,
                or_(MediaItem.rating.is_(None), MediaItem.rating <= 0),
            ),
        )
        if release_state == "unreleased":
            stmt = stmt.where(unreleased_expr)
        else:
            stmt = stmt.where(not_(unreleased_expr))

    if publication_status is not None:
        stmt = stmt.where(MediaItem.publication_status == publication_status)

    if source_format is not None:
        stmt = stmt.where(MediaItem.source_format == source_format)

    count_stmt = select(func.count()).select_from(stmt.subquery())
    total = db.scalar(count_stmt) or 0

    sort_column = SORTABLE_COLUMNS.get(sort)
    if sort_column is None:
        # Defensive: FastAPI validates the literal before we get here.
        raise HTTPException(status_code=422, detail=f"Unknown sort field: {sort}")
    primary_order = direction(sort_column)
    if sort in NULLS_LAST_COLUMNS:
        primary_order = primary_order.nulls_last()
    order_by = [primary_order, direction(MediaItem.id)]
    stmt = stmt.options(selectinload(MediaItem.library)).order_by(*order_by)
    stmt = stmt.offset((page - 1) * page_size).limit(page_size)

    items = list(db.scalars(stmt))
    return items, total


def list_available_years(
    db: Session, *, category: CategoryCode | None = None
) -> list[int]:
    """Return distinct release years present in the catalog, descending."""
    stmt = (
        select(MediaItem.release_year)
        .distinct()
        .where(MediaItem.release_year.is_not(None))
    )
    if category is not None:
        stmt = stmt.join(MediaItem.category).where(Category.code == category.value)
    stmt = stmt.order_by(sa_desc(MediaItem.release_year))
    return [int(y) for y in db.scalars(stmt) if y is not None]


def list_available_formats(
    db: Session,
    *,
    category: CategoryCode | None = None,
    include_archived: bool = False,
) -> list[tuple[str, int]]:
    """Return distinct ``source_format`` values with item counts, ordered by count desc."""
    stmt = select(MediaItem.source_format, func.count(MediaItem.id)).where(
        MediaItem.source_format.is_not(None)
    )
    if category is not None:
        stmt = stmt.join(MediaItem.category).where(Category.code == category.value)
    if not include_archived:
        stmt = stmt.outerjoin(MediaItem.library).where(
            or_(
                LibraryEntry.status.is_(None),
                LibraryEntry.status != LibraryStatus.NOT_WANTED.value,
            )
        )
    stmt = stmt.group_by(MediaItem.source_format).order_by(
        sa_desc(func.count(MediaItem.id)), sa_asc(MediaItem.source_format)
    )
    return [(str(fmt), int(cnt)) for fmt, cnt in db.execute(stmt).all() if fmt]


def get_catalog_stats(db: Session, *, recent_limit: int = 8) -> CatalogStatsResponse:
    """Return aggregated catalog and user-library counts across the database."""
    total = int(db.scalar(select(func.count(MediaItem.id))) or 0)

    by_category: dict[str, int] = {code.value: 0 for code in CategoryCode}
    cat_rows = db.execute(
        select(Category.code, func.count(MediaItem.id))
        .outerjoin(MediaItem, MediaItem.category_id == Category.id)
        .group_by(Category.code)
    ).all()
    for code, count in cat_rows:
        by_category[str(code)] = int(count or 0)

    by_status: dict[str, int] = {s.value: 0 for s in LibraryStatus}
    status_rows = db.execute(
        select(LibraryEntry.status, func.count(LibraryEntry.media_id))
        .where(LibraryEntry.status.is_not(None))
        .group_by(LibraryEntry.status)
    ).all()
    with_status = 0
    for st, count in status_rows:
        c = int(count or 0)
        by_status[str(st)] = c
        with_status += c

    favorites = int(
        db.scalar(
            select(func.count(LibraryEntry.media_id)).where(LibraryEntry.is_favorite.is_(True))
        )
        or 0
    )

    recent_stmt = (
        select(MediaItem)
        .join(MediaItem.category)
        .options(selectinload(MediaItem.library))
        .order_by(sa_desc(MediaItem.created_at), sa_desc(MediaItem.id))
        .limit(recent_limit)
    )
    recent_items = [media_item_to_read(item) for item in db.scalars(recent_stmt)]

    return CatalogStatsResponse(
        total=total,
        favorites=favorites,
        with_status=with_status,
        without_status=max(0, total - with_status),
        by_category=by_category,
        by_status=by_status,
        recent_items=recent_items,
    )


# --- library ----------------------------------------------------------------


def update_library(db: Session, media_id: int, payload: LibraryEntryUpdate) -> LibraryEntry:
    """Create or partially update the library entry of a media item.

    Only the user-owned fields (status, favorite, note) are touched —
    media metadata is never modified here.
    """
    media = db.get(MediaItem, media_id)
    if media is None:
        raise HTTPException(status_code=404, detail="Media item not found")

    entry = db.get(LibraryEntry, media_id)
    if entry is None:
        entry = LibraryEntry(media_id=media_id, status=None, is_favorite=False)
        db.add(entry)

    provided = payload.model_fields_set
    if "status" in provided:
        next_status = payload.status.value if payload.status is not None else None
        entry.status = next_status
        if next_status in (
            LibraryStatus.WATCHED.value,
            LibraryStatus.PLAYED.value,
            LibraryStatus.READ.value,
        ):
            if "user_rating" not in provided and entry.user_rating is None:
                entry.user_rating = 5
        else:
            if "user_rating" not in provided:
                entry.user_rating = None
    if "user_rating" in provided:
        entry.user_rating = payload.user_rating
    if "is_favorite" in provided:
        entry.is_favorite = bool(payload.is_favorite)
    if "personal_note" in provided:
        entry.personal_note = payload.personal_note

    db.commit()
    db.refresh(entry)
    return entry

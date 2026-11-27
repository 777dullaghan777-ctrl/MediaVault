from __future__ import annotations

import re
from datetime import date, datetime
from enum import StrEnum

from sqlalchemy import Boolean, Date, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


_SEARCH_PUNCT_RE = re.compile(r"[^\w\s]+", re.UNICODE)
_SEARCH_WS_RE = re.compile(r"\s+")


def _normalize_search_text(value: str) -> str:
    cleaned = _SEARCH_PUNCT_RE.sub(" ", value.casefold().replace("ё", "е").replace("_", " "))
    return _SEARCH_WS_RE.sub(" ", cleaned).strip()


def _ci_contains(haystack, needle) -> int:
    """Case-insensitive substring match with full Unicode support.

    SQLite ``LIKE`` is ASCII-only for case folding; this registered function
    makes server-side search work for Cyrillic titles as well.
    """
    if haystack is None or needle is None:
        return 0
    return 1 if needle.casefold() in haystack.casefold() else 0


def _norm_match(haystack, needle) -> int:
    """Punctuation-insensitive, yo/ye-normalized substring and token match."""
    if haystack is None or needle is None:
        return 0
    norm_needle = _normalize_search_text(str(needle))
    if not norm_needle:
        return 1
    norm_hay = _normalize_search_text(str(haystack))
    if not norm_hay:
        return 0
    if norm_needle in norm_hay:
        return 1
    tokens = norm_needle.split(" ")
    if len(tokens) >= 2 and all(tok in norm_hay for tok in tokens):
        return 1
    return 0


class CategoryCode(StrEnum):
    GAME = "game"
    ANIME = "anime"
    SERIES = "series"
    MOVIE = "movie"
    ANIMATION = "animation"
    MANGA = "manga"


class LibraryStatus(StrEnum):
    PLAYED = "played"
    WANT_TO_PLAY = "want_to_play"
    WATCHED = "watched"
    WANT_TO_WATCH = "want_to_watch"
    READ = "read"
    WANT_TO_READ = "want_to_read"
    NOT_WANTED = "not_wanted"


class Category(Base):
    __tablename__ = "categories"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name_ru: Mapped[str] = mapped_column(String(80))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    media: Mapped[list[MediaItem]] = relationship(back_populates="category")


class MediaItem(Base):
    __tablename__ = "media_items"
    __table_args__ = (UniqueConstraint("category_id", "external_source", "external_id", name="uq_media_source_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id", ondelete="RESTRICT"), index=True)
    title_ru: Mapped[str] = mapped_column(String(500), index=True)
    title_original: Mapped[str | None] = mapped_column(String(500), nullable=True)
    title_en: Mapped[str | None] = mapped_column(String(500), nullable=True)
    alt_titles: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    release_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    release_year: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    image_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True, index=True)
    logo_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    backdrop_url: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    screenshots_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    source_format: Mapped[str | None] = mapped_column(String(32), nullable=True)
    publication_status: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    external_source: Mapped[str | None] = mapped_column(String(32), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    category: Mapped[Category] = relationship(back_populates="media")
    library: Mapped[LibraryEntry | None] = relationship(back_populates="media", cascade="all, delete-orphan", single_parent=True)


class LibraryEntry(Base):
    __tablename__ = "user_library"
    media_id: Mapped[int] = mapped_column(ForeignKey("media_items.id", ondelete="RESTRICT"), primary_key=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    user_rating: Mapped[int | None] = mapped_column(Integer, nullable=True)
    is_favorite: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    personal_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    media: Mapped[MediaItem] = relationship(back_populates="library")


class ImportJobRecord(Base):
    """Persistent import job state so progress survives restarts."""

    __tablename__ = "import_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    page_size: Mapped[int] = mapped_column(Integer, nullable=False)
    max_items: Mapped[int] = mapped_column(Integer, nullable=False)
    max_pages: Mapped[int] = mapped_column(Integer, nullable=False)
    checkpoint_page: Mapped[int] = mapped_column(Integer, nullable=False)
    checkpoint_page_size: Mapped[int] = mapped_column(Integer, nullable=False)
    checkpoint_token: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pages_fetched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retries: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_seen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_imported: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_existing: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    errors_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SyncCursorRecord(Base):
    """Last successful sync state per external source."""

    __tablename__ = "sync_cursors"

    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cursor_token: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_page: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completeness: Mapped[str] = mapped_column(String(32), nullable=False, default="partial")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class SyncHistoryRecord(Base):
    """Audit log of completed/failed/cancelled sync runs."""

    __tablename__ = "sync_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    items_seen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_imported: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_existing: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_skipped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    items_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)


class AppSettingRecord(Base):
    """Persistent key-value application settings stored as JSON."""

    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value_json: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )


def create_engine_with_pragmas(database_url: str):
    engine = create_engine(database_url, connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()
        dbapi_connection.create_function("ci_contains", 2, _ci_contains, deterministic=True)
        dbapi_connection.create_function("norm_match", 2, _norm_match, deterministic=True)

    return engine

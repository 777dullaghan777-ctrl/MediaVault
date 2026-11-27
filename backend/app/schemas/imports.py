"""Pydantic DTOs (request/response models) for import endpoints."""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, HttpUrl

from app.database.models import CategoryCode
from app.importers.base import AdapterHealthStatus, ImportErrorKind, PageCursor


class ImportJobStatus(StrEnum):
    """Lifecycle of an import job.

    Terminal states: ``failed``, ``completed``, ``cancelled``, ``partial``.
    """

    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    FAILED = "failed"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    PARTIAL = "partial"


class ImportStage(StrEnum):
    """Pipeline stage an error occurred in."""

    ENUMERATE = "enumerate"
    NORMALIZE = "normalize"
    PERSIST = "persist"


class ImportJobError(BaseModel):
    kind: ImportErrorKind
    stage: ImportStage
    message: str


class ImportJobCreate(BaseModel):
    """Request body for creating an import job (bounded popular or incremental scope)."""

    source: str = Field(min_length=1, max_length=32)
    scope: Literal["popular", "incremental"] = "popular"
    category: CategoryCode | None = None
    page_size: int = Field(default=20, ge=1, le=100)
    max_items: int = Field(default=100, ge=1, le=1000)
    max_pages: int | None = Field(default=None, ge=1, le=1000)


class ImportJobRead(BaseModel):
    id: str
    source: str
    scope: str
    status: ImportJobStatus
    page_size: int
    max_items: int
    max_pages: int
    checkpoint: PageCursor | None
    pages_fetched: int
    retries: int
    items_seen: int
    items_imported: int
    items_existing: int
    items_skipped: int
    items_failed: int
    errors: list[ImportJobError]
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class ImportJobListResponse(BaseModel):
    items: list[ImportJobRead]
    total: int


class AdapterInfoRead(BaseModel):
    source: str
    status: AdapterHealthStatus
    detail: str | None = None


class ImportRunRequest(BaseModel):
    """Optional run parameters (run processes at most ``page_limit`` pages)."""

    page_limit: int | None = Field(default=None, ge=1, le=1000)


class ImportSyncRequest(BaseModel):
    """Request body for ``POST /imports/sync`` ("Обновить базу")."""

    source: str = Field(min_length=1, max_length=32)
    category: CategoryCode | None = None
    page_size: int = Field(default=20, ge=1, le=100)
    max_items: int = Field(default=60, ge=1, le=1000)
    max_pages: int | None = Field(default=None, ge=1, le=1000)


class TmdbKeyUpdateRequest(BaseModel):
    """Request body for ``POST /imports/tmdb-key``."""

    key: str = Field(min_length=8, max_length=1000)


class SyncCursorRead(BaseModel):
    source: str
    last_synced_at: datetime | None
    cursor_token: str | None
    last_page: int | None
    completeness: str
    updated_at: datetime


class SyncHistoryRead(BaseModel):
    id: int
    job_id: str | None
    source: str
    scope: str
    status: str
    items_seen: int
    items_imported: int
    items_existing: int
    items_skipped: int
    items_failed: int
    started_at: datetime
    finished_at: datetime | None
    detail: str | None


class ExternalSearchResultItem(BaseModel):
    external_source: str
    external_id: str
    category: CategoryCode
    title_ru: str
    title_original: str | None = None
    title_en: str | None = None
    alt_titles: str | None = None
    description: str | None = None
    release_date: date | None = None
    release_year: int | None = None
    image_url: str | None = None
    rating: float | None = None
    logo_url: str | None = None
    backdrop_url: str | None = None
    screenshots: list[str] = Field(default_factory=list)
    source_format: str | None = None
    publication_status: str | None = None
    existing_media_id: int | None = None
    existing_status: str | None = None
    existing_user_rating: int | None = None
    existing_is_favorite: bool = False


class ExternalSearchResponse(BaseModel):
    source: str
    query: str
    items: list[ExternalSearchResultItem]


class ExternalImportItemRequest(BaseModel):
    external_source: str = Field(min_length=1, max_length=32)
    external_id: str = Field(min_length=1, max_length=128)
    category: CategoryCode
    title_ru: str = Field(min_length=1, max_length=500)
    title_original: str | None = Field(default=None, max_length=500)
    title_en: str | None = Field(default=None, max_length=500)
    alt_titles: str | None = None
    description: str | None = None
    release_date: date | None = None
    release_year: int | None = Field(default=None, ge=1800, le=2100)
    image_url: HttpUrl | None = None
    rating: float | None = Field(default=None, ge=0.0, le=10.0)
    logo_url: HttpUrl | None = None
    backdrop_url: HttpUrl | None = None
    screenshots: list[HttpUrl] = Field(default_factory=list)
    source_format: str | None = Field(default=None, max_length=32)
    publication_status: str | None = Field(default=None, max_length=32)


class MangaDexBackfillResponse(BaseModel):
    updated: int
    remaining_without_status: int

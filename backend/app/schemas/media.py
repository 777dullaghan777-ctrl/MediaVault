"""Pydantic DTOs (request/response models)."""

from __future__ import annotations

from datetime import date, datetime
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, TypeAdapter, field_validator, model_validator

from app.database.models import CategoryCode, LibraryStatus

_HTTP_URL_ADAPTER = TypeAdapter(HttpUrl)
_LOCAL_UPLOAD_URL_RE = re.compile(r"^/api/v1/media/uploads/[a-f0-9]{32}\.(?:jpg|png|webp|gif|avif)$")


def _validate_media_image_url(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if _LOCAL_UPLOAD_URL_RE.fullmatch(text):
        return text
    return str(_HTTP_URL_ADAPTER.validate_python(text))

# --- reusable types ---------------------------------------------------------

SortField = Literal[
    "created_at",
    "updated_at",
    "release_date",
    "release_year",
    "rating",
    "title_ru",
    "title_original",
]
SortOrder = Literal["asc", "desc"]
StatusFilterParam = Literal[
    "played",
    "want_to_play",
    "watched",
    "want_to_watch",
    "read",
    "want_to_read",
    "not_wanted",
    "no_status",
]
ReleaseStateParam = Literal["released", "unreleased"]
PublicationStatusFilterParam = Literal["completed", "ongoing", "hiatus", "cancelled"]


class _EmptyStrToNoneMixin:
    """Normalize blank strings of optional text fields to ``None``."""

    @field_validator(
        "title_original",
        "title_en",
        "image_url",
        "logo_url",
        "backdrop_url",
        "source_format",
        "publication_status",
        "external_source",
        "external_id",
        "description",
        mode="before",
        check_fields=False,
    )
    @classmethod
    def _blank_to_none(cls, value):
        if isinstance(value, str) and not value.strip():
            return None
        return value


# --- categories -------------------------------------------------------------


class CategoryRead(BaseModel):
    id: int
    code: str
    name_ru: str
    sort_order: int


class FormatCountRead(BaseModel):
    format: str
    count: int


# --- library ----------------------------------------------------------------


class LibraryEntryRead(BaseModel):
    media_id: int
    status: LibraryStatus | None = None
    user_rating: int | None = None
    is_favorite: bool = False
    personal_note: str | None = None


class LibraryEntryUpdate(_EmptyStrToNoneMixin, BaseModel):
    """PATCH payload for user-owned library fields.

    Only fields present in the request body are updated. ``status`` and
    ``personal_note`` accept ``null`` to clear the value; ``is_favorite``
    must be a boolean when provided.
    """

    status: LibraryStatus | None = None
    user_rating: int | None = Field(default=None, ge=0, le=10)
    is_favorite: bool | None = None
    personal_note: str | None = None

    @model_validator(mode="after")
    def _reject_null_favorite(self) -> "LibraryEntryUpdate":
        if "is_favorite" in self.model_fields_set and self.is_favorite is None:
            raise ValueError("is_favorite must not be null")
        return self


# --- media ------------------------------------------------------------------


class MediaItemCreate(_EmptyStrToNoneMixin, BaseModel):
    category: CategoryCode
    title_ru: str = Field(min_length=1, max_length=500)
    title_original: str | None = Field(default=None, max_length=500)
    title_en: str | None = Field(default=None, max_length=500)
    alt_titles: str | None = None
    description: str | None = None
    release_date: date | None = None
    release_year: int | None = Field(default=None, ge=1800, le=2100)
    image_url: str | None = None
    rating: float | None = Field(default=None, ge=0.0, le=10.0)
    logo_url: str | None = None
    backdrop_url: str | None = None
    screenshots: list[str] = Field(default_factory=list)
    source_format: str | None = Field(default=None, max_length=32)
    publication_status: str | None = Field(default=None, max_length=32)
    external_source: str | None = Field(default=None, max_length=32)
    external_id: str | None = Field(default=None, max_length=128)

    @field_validator("image_url", "logo_url", "backdrop_url", mode="before")
    @classmethod
    def _validate_single_url(cls, value):
        return _validate_media_image_url(value)

    @field_validator("screenshots", mode="before")
    @classmethod
    def _validate_screenshots(cls, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("screenshots must be a list of URLs")
        result: list[str] = []
        for entry in value:
            validated = _validate_media_image_url(entry)
            if validated is not None:
                result.append(validated)
        return result

    @field_validator("title_ru")
    @classmethod
    def _strip_title(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("title_ru must not be empty")
        return stripped


class ImageUploadRequest(BaseModel):
    data_base64: str = Field(min_length=1)
    filename: str | None = Field(default=None, max_length=255)


class ImageUploadResponse(BaseModel):
    url: str
    filename: str
    size_bytes: int
    content_type: str


class MediaItemRead(BaseModel):
    id: int
    category: str
    title_ru: str
    title_original: str | None
    title_en: str | None
    description: str | None
    release_date: date | None
    release_year: int | None
    image_url: str | None
    rating: float | None = None
    logo_url: str | None = None
    backdrop_url: str | None = None
    screenshots: list[str] = Field(default_factory=list)
    source_format: str | None
    publication_status: str | None = None
    external_source: str | None
    external_id: str | None
    created_at: datetime
    updated_at: datetime
    library: LibraryEntryRead


class MediaListResponse(BaseModel):
    items: list[MediaItemRead]
    total: int
    page: int
    page_size: int
    pages: int


class CatalogStatsResponse(BaseModel):
    total: int
    favorites: int
    with_status: int
    without_status: int
    by_category: dict[str, int]
    by_status: dict[str, int]
    recent_items: list[MediaItemRead]

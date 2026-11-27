"""Pydantic schemas for AI recommendations."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from app.database.models import CategoryCode

RecommendationTargetType = Literal["game", "movie", "series", "anime", "animation", "manga"]


class RecommendationProfileItem(BaseModel):
    media_id: int
    category: str
    title_ru: str
    title_original: str | None = None
    release_year: int | None = None
    status: str
    user_rating: int
    is_favorite: bool = False
    personal_note: str | None = None


class RecommendationProfileResponse(BaseModel):
    model: str
    provider_url: str
    configured: bool
    rated_count: int
    excluded_count: int
    average_rating: float | None = None
    rated_items: list[RecommendationProfileItem] = Field(default_factory=list)
    prompt_preview: str


class RecommendationRequest(BaseModel):
    target_type: RecommendationTargetType = "game"
    count: int = Field(default=10, ge=1, le=20)
    custom_wish: str | None = Field(default=None, max_length=500)
    exclude_titles: list[str] = Field(default_factory=list)


class RecommendationItem(BaseModel):
    title_ru: str
    title_original: str | None = None
    title_en: str | None = None
    category: CategoryCode
    release_date: date | None = None
    release_year: int | None = None
    description: str | None = None
    reason: str
    recommendation_kind: Literal["hit", "unexpected"] | None = None
    genres: str | None = None
    risks: str | None = None
    completion_info: str | None = None
    audience_rating_text: str | None = None
    image_url: str | None = None
    rating: float | None = None
    logo_url: str | None = None
    backdrop_url: str | None = None
    screenshots: list[str] = Field(default_factory=list)
    source_format: str | None = None
    publication_status: str | None = None
    external_source: str | None = None
    external_id: str | None = None
    existing_media_id: int | None = None
    existing_status: str | None = None
    existing_user_rating: int | None = None
    existing_is_favorite: bool = False


class RecommendationResponse(BaseModel):
    target_type: RecommendationTargetType
    model: str
    rated_count: int
    excluded_count: int
    prompt_used: str
    items: list[RecommendationItem]

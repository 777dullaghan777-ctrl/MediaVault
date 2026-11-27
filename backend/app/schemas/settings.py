"""Pydantic schemas for application settings (AI, appearance, experience)."""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

ThemePresetCode = Literal[
    "midnight",
    "amethyst",
    "emerald",
    "amber",
    "cyber_rose",
    "nordic",
    "paper_light",
    "warm_sand",
    "custom",
]

SortFieldSetting = Literal[
    "created_at",
    "updated_at",
    "release_date",
    "release_year",
    "rating",
    "title_ru",
    "title_original",
]


def _validate_hex_color(value: str) -> str:
    cleaned = value.strip()
    if not _HEX_COLOR_RE.fullmatch(cleaned):
        raise ValueError("Цвет должен быть в формате #RRGGBB")
    return cleaned.lower()


class PaletteColors(BaseModel):
    bg: str = "#0f1117"
    surface: str = "#171a22"
    surface2: str = "#202430"
    accent: str = "#5b8cff"
    text: str = "#eaecf2"
    textMuted: str = "#939aa9"

    @field_validator("bg", "surface", "surface2", "accent", "text", "textMuted")
    @classmethod
    def check_hex(cls, value: str) -> str:
        return _validate_hex_color(value)


class AppearanceSettings(BaseModel):
    preset: ThemePresetCode = "midnight"
    custom_colors: PaletteColors | None = None
    border_radius: Literal["sharp", "medium", "rounded"] = "medium"
    density: Literal["compact", "comfortable", "spacious"] = "comfortable"
    card_size: Literal["small", "medium", "large"] = "medium"
    font_scale: Literal[90, 100, 110] = 100
    header_style: Literal["glass", "solid"] = "glass"
    reduce_motion: bool = False


class ExperienceSettings(BaseModel):
    default_view: Literal["grid", "list"] = "grid"
    default_page_size: Literal[20, 40, 60, 100] = 20
    default_sort: SortFieldSetting = "created_at"
    default_order: Literal["asc", "desc"] = "desc"
    infinite_scroll: bool = False
    show_ratings_on_cards: bool = True
    show_original_titles: bool = True
    show_quick_actions: bool = True


class AiSettingsRead(BaseModel):
    model: str
    base_url: str
    fallback_enabled: bool = True
    fallback_models: list[str] = Field(default_factory=list)
    configured: bool
    api_key_hint: str | None = None
    proxy_url: str | None = None


class AiSettingsUpdate(BaseModel):
    model: str | None = Field(default=None, min_length=1, max_length=200)
    base_url: str | None = Field(default=None, min_length=8, max_length=500)
    fallback_enabled: bool | None = None
    fallback_models: list[str] | None = None
    api_key: str | None = Field(default=None, max_length=1000)


class AppSettingsRead(BaseModel):
    ai: AiSettingsRead
    appearance: AppearanceSettings
    experience: ExperienceSettings


class AppSettingsUpdate(BaseModel):
    ai: AiSettingsUpdate | None = None
    appearance: AppearanceSettings | None = None
    experience: ExperienceSettings | None = None


class AiModelsResponse(BaseModel):
    models: list[str]
    source: Literal["live", "preset"]
    detail: str | None = None


class AiTestResponse(BaseModel):
    ok: bool
    model: str
    latency_ms: int
    detail: str

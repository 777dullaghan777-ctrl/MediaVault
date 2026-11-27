"""RAWG (rawg.io) import adapter (PC games only, excludes DLC)."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import httpx

from app.config import settings
from app.database.models import CategoryCode
from app.importers.base import (
    PC_PLATFORM_SLUG,
    AdapterHealth,
    AdapterHealthStatus,
    AdapterNotConfiguredError,
    ImportAdapter,
    ImportPage,
    NormalizedItem,
    PageCursor,
    PermanentImportError,
    RateLimitPolicy,
    RawRecord,
    TransientImportError,
    pc_game_eligibility,
    resolve_outbound_proxy,
)

RAWG_API_BASE_URL = "https://api.rawg.io/api"
RAWG_GAMES_PATH = "/games"
RAWG_API_DOCS_URL = "https://rawg.io/apidocs"
RAWG_API_KEY_ENV = "MEDIAVAULT_RAWG_API_KEY"

_DLC_TITLE_RE = re.compile(
    r"\b(dlc|expansion\s+pack|season\s+pass|soundtrack|artbook|upgrade\s+pack)\b",
    re.IGNORECASE,
)


def _extract_platforms(raw: RawRecord) -> tuple[str, ...]:
    slugs: list[str] = []
    for key in ("parent_platforms", "platforms"):
        entries = raw.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            platform_obj = entry.get("platform")
            if isinstance(platform_obj, dict):
                slug = str(platform_obj.get("slug") or "").strip().lower()
                if slug:
                    if slug in {"pc", "windows", "macos", "mac", "linux"}:
                        if PC_PLATFORM_SLUG not in slugs:
                            slugs.append(PC_PLATFORM_SLUG)
                    elif slug not in slugs:
                        slugs.append(slug)
    return tuple(slugs)


def _is_dlc_record(raw: RawRecord) -> bool:
    if raw.get("parent_game") is not None:
        return True
    parents_count = raw.get("parents_count")
    if isinstance(parents_count, int) and parents_count > 0:
        return True
    title = str(raw.get("name") or "")
    if _DLC_TITLE_RE.search(title):
        return True
    tags = raw.get("tags") or []
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, dict) and str(tag.get("slug") or "").lower() in {"dlc", "soundtrack"}:
                return True
    return False


def _parse_date(value: Any) -> tuple[date | None, int | None]:
    if not isinstance(value, str) or not value.strip():
        return None, None
    try:
        parsed = date.fromisoformat(value.strip()[:10])
        return parsed, parsed.year
    except ValueError:
        return None, None


class RawgAdapter(ImportAdapter):
    """Popular-scope and incremental RAWG adapter (game category, PC only)."""

    source = "rawg"
    # Local conservative budget between page fetches.
    rate_limit_policy = RateLimitPolicy(min_interval_seconds=1.0)

    # v1 scope: import PC games only (no DLC).
    eligibility = staticmethod(pc_game_eligibility)

    def __init__(
        self,
        *,
        api_key: str | None = None,
        transport: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        timeout: float = 15.0,
    ):
        self._api_key = api_key or None
        self._transport = transport
        self._timeout = timeout

    @classmethod
    def from_env(cls) -> "RawgAdapter":
        return cls(api_key=os.environ.get(RAWG_API_KEY_ENV) or settings.rawg_api_key)

    def health(self) -> AdapterHealth:
        if not self._api_key:
            return AdapterHealth(
                source=self.source,
                status=AdapterHealthStatus.NOT_CONFIGURED,
                detail=f"Задайте {RAWG_API_KEY_ENV} в .env или переменных окружения для работы RAWG.",
            )
        return AdapterHealth(
            source=self.source,
            status=AdapterHealthStatus.AVAILABLE,
            detail="RAWG API ключ задан, адаптер готов к работе.",
        )

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{RAWG_API_BASE_URL}{path}"
        if self._transport is not None:
            return self._transport(url, params)

        try:
            with httpx.Client(
                proxy=resolve_outbound_proxy(),
                trust_env=False,
                timeout=self._timeout,
            ) as client:
                response = client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise TransientImportError(f"RAWG network error: {exc}") from exc

        if response.status_code in (401, 403):
            raise AdapterNotConfiguredError(
                f"RAWG authorization failed (HTTP {response.status_code})"
            )
        if response.status_code == 429 or response.status_code >= 500:
            raise TransientImportError(
                f"RAWG temporary HTTP {response.status_code}: {response.text[:200]}"
            )
        if response.status_code >= 400:
            raise PermanentImportError(
                f"RAWG HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise PermanentImportError(f"RAWG invalid JSON response: {exc}") from exc
        if not isinstance(payload, dict):
            raise PermanentImportError("RAWG response is not a JSON object")
        return payload

    def enumerate_pages(self, cursor: PageCursor) -> ImportPage:
        self._require_configured()
        page_size = min(cursor.page_size, 40)
        params: dict[str, Any] = {
            "key": self._api_key,
            "parent_platforms": "1",
            "page": cursor.page,
            "page_size": page_size,
            "ordering": "-added",
        }
        if cursor.token and cursor.token.startswith("since:"):
            raw_ts = cursor.token.split(":", 1)[1].strip()
            if raw_ts.isdigit():
                since_date = datetime.fromtimestamp(int(raw_ts), UTC).date().isoformat()
                today = datetime.now(UTC).date().isoformat()
                params["dates"] = f"{since_date},{today}"
                params["ordering"] = "-updated"

        payload = self._get(RAWG_GAMES_PATH, params)
        records = payload.get("results") or []
        if not isinstance(records, list):
            raise PermanentImportError("RAWG results field is not a list")

        next_url = payload.get("next")
        next_cursor = (
            PageCursor(page=cursor.page + 1, page_size=page_size, token=cursor.token)
            if next_url
            else None
        )
        return ImportPage(records=records, next_cursor=next_cursor)

    def normalize(self, raw: RawRecord) -> NormalizedItem:
        self._require_configured()
        raw_id = raw.get("id")
        if raw_id is None:
            raise PermanentImportError("RAWG record missing id")

        title = str(raw.get("name") or "").strip()
        if not title:
            raise PermanentImportError(f"RAWG record {raw_id} missing name")

        title_original = str(raw.get("name_original") or title).strip()
        release_date, release_year = _parse_date(raw.get("released"))

        metacritic = raw.get("metacritic")
        raw_rating = raw.get("rating")
        rating: float | None = None
        if isinstance(metacritic, (int, float)) and metacritic > 0:
            rating = round(min(10.0, float(metacritic) / 10.0), 1)
        elif isinstance(raw_rating, (int, float)) and raw_rating > 0:
            rating = round(min(10.0, float(raw_rating) * 2.0), 1)

        screenshots: list[str] = []
        for shot in raw.get("short_screenshots") or []:
            if isinstance(shot, dict) and isinstance(shot.get("image"), str) and shot["image"]:
                screenshots.append(shot["image"])

        description = raw.get("description_raw") or raw.get("description") or None
        if isinstance(description, str):
            description = description.strip() or None

        return NormalizedItem(
            external_source=self.source,
            external_id=str(raw_id),
            category=CategoryCode.GAME,
            title_ru=title[:500],
            title_original=title_original[:500] if title_original else None,
            title_en=title[:500],
            description=description,
            release_date=release_date,
            release_year=release_year,
            image_url=raw.get("background_image") or None,
            rating=rating,
            backdrop_url=raw.get("background_image_additional") or None,
            screenshots=tuple(screenshots[:10]),
            source_format="pc_game",
            platforms=_extract_platforms(raw),
            is_dlc=_is_dlc_record(raw),
        )

    def _require_configured(self) -> None:
        if not self._api_key:
            raise AdapterNotConfiguredError(
                f"RAWG adapter is not configured: set the {RAWG_API_KEY_ENV} "
                "environment variable."
            )

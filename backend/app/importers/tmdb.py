"""TMDB (themoviedb.org) import adapter (movies, TV series, and feature animation)."""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from datetime import date
from typing import Any

import httpx

from app.config import settings
from app.database.models import CategoryCode
from app.importers.base import (
    ANIME_MOVIE_SOURCE_FORMAT,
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
    resolve_outbound_proxy,
)

TMDB_API_BASE_URL = "https://api.themoviedb.org/3"
TMDB_API_DOCS_URL = "https://developer.themoviedb.org"
TMDB_ACCESS_TOKEN_ENV = "MEDIAVAULT_TMDB_ACCESS_TOKEN"
TMDB_API_KEY_ENV = "MEDIAVAULT_TMDB_API_KEY"
TMDB_IMAGE_BASE_W500 = "https://image.tmdb.org/t/p/w500"
TMDB_IMAGE_BASE_W1280 = "https://image.tmdb.org/t/p/w1280"
TMDB_ANIMATION_GENRE_ID = 16
_TMDB_URL_RE = re.compile(r"themoviedb\.org/(movie|tv)/(\d+)", re.IGNORECASE)
_TMDB_TYPED_ID_RE = re.compile(r"^(movie|tv):(\d+)$", re.IGNORECASE)


def _full_image_url(path: Any, base: str) -> str | None:
    if not isinstance(path, str) or not path.strip():
        return None
    cleaned = path.strip()
    if cleaned.startswith("http://") or cleaned.startswith("https://"):
        return cleaned
    if not cleaned.startswith("/"):
        cleaned = f"/{cleaned}"
    return f"{base}{cleaned}"


def _parse_date(value: Any) -> tuple[date | None, int | None]:
    if not isinstance(value, str) or not value.strip():
        return None, None
    try:
        parsed = date.fromisoformat(value.strip()[:10])
        return parsed, parsed.year
    except ValueError:
        return None, None


def _genre_ids(raw: RawRecord) -> set[int]:
    ids: set[int] = set()
    for g in raw.get("genre_ids") or []:
        if isinstance(g, int):
            ids.add(g)
    for g in raw.get("genres") or []:
        if isinstance(g, dict) and isinstance(g.get("id"), int):
            ids.add(g["id"])
    return ids


def _is_japanese_origin(raw: RawRecord) -> bool:
    if str(raw.get("original_language") or "").lower() == "ja":
        return True
    countries = raw.get("origin_country") or []
    return isinstance(countries, list) and "JP" in [str(c).upper() for c in countries]


class TmdbAdapter(ImportAdapter):
    """Popular-scope TMDB adapter (movie / series / animation / anime TV)."""

    source = "tmdb"
    rate_limit_policy = RateLimitPolicy(min_interval_seconds=0.35)

    def __init__(
        self,
        *,
        access_token: str | None = None,
        api_key: str | None = None,
        transport: Callable[[str, dict[str, Any], dict[str, str]], dict[str, Any]] | None = None,
        timeout: float = 15.0,
    ):
        clean_token = (access_token or "").strip() or None
        if clean_token and clean_token.lower().startswith("bearer "):
            clean_token = clean_token[7:].strip() or None
        clean_key = (api_key or "").strip() or None
        if clean_key and clean_key.lower().startswith("bearer "):
            clean_key = clean_key[7:].strip() or None

        if clean_key and not clean_token and (clean_key.startswith("eyJ") or len(clean_key) > 60):
            clean_token = clean_key
            clean_key = None
        elif clean_token and not clean_key and not clean_token.startswith("eyJ") and len(clean_token) <= 60:
            clean_key = clean_token
            clean_token = None

        self._access_token = clean_token
        self._api_key = clean_key
        self._transport = transport
        self._timeout = timeout

    @classmethod
    def from_env(cls) -> "TmdbAdapter":
        return cls(
            access_token=os.environ.get(TMDB_ACCESS_TOKEN_ENV) or settings.tmdb_access_token,
            api_key=os.environ.get(TMDB_API_KEY_ENV) or settings.tmdb_api_key,
        )

    def _is_configured(self) -> bool:
        return bool(self._access_token or self._api_key)

    def health(self) -> AdapterHealth:
        if not self._is_configured():
            return AdapterHealth(
                source=self.source,
                status=AdapterHealthStatus.NOT_CONFIGURED,
                detail=(
                    f"Задайте {TMDB_ACCESS_TOKEN_ENV} или {TMDB_API_KEY_ENV} в .env "
                    "для работы TMDB."
                ),
            )
        return AdapterHealth(
            source=self.source,
            status=AdapterHealthStatus.AVAILABLE,
            detail="TMDB токен/ключ задан, адаптер готов к работе.",
        )

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{TMDB_API_BASE_URL}{path}"
        headers: dict[str, str] = {"Accept": "application/json"}
        req_params = dict(params)
        if self._access_token:
            headers["Authorization"] = f"Bearer {self._access_token}"
        elif self._api_key:
            req_params["api_key"] = self._api_key

        if self._transport is not None:
            return self._transport(url, req_params, headers)

        try:
            with httpx.Client(
                proxy=resolve_outbound_proxy(),
                trust_env=False,
                timeout=self._timeout,
            ) as client:
                response = client.get(url, params=req_params, headers=headers)
        except httpx.HTTPError as exc:
            raise TransientImportError(f"TMDB network error: {exc}") from exc

        if response.status_code in (401, 403):
            raise AdapterNotConfiguredError(
                f"TMDB authorization failed (HTTP {response.status_code})"
            )
        if response.status_code == 429 or response.status_code >= 500:
            raise TransientImportError(
                f"TMDB temporary HTTP {response.status_code}: {response.text[:200]}"
            )
        if response.status_code >= 400:
            raise PermanentImportError(
                f"TMDB HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise PermanentImportError(f"TMDB invalid JSON response: {exc}") from exc
        if not isinstance(payload, dict):
            raise PermanentImportError("TMDB response is not a JSON object")
        return payload

    def enumerate_pages(self, cursor: PageCursor) -> ImportPage:
        self._require_configured()
        token = cursor.token or ""
        category_filter = token[4:] if token.startswith("cat:") else None

        if category_filter in ("movie", "animation", "animation:movie"):
            media_kind = "movie"
        elif category_filter in ("series", "anime", "animation:tv"):
            media_kind = "tv"
        else:
            # Alternates /discover/movie and /discover/tv via cursor.token ("movie" | "tv").
            media_kind = "tv" if token == "tv" else "movie"

        path = f"/discover/{media_kind}"
        params: dict[str, Any] = {
            "language": "ru-RU",
            "sort_by": "popularity.desc",
            "page": cursor.page,
            "include_adult": "false",
        }
        if category_filter == "movie":
            params["without_genres"] = "16"
        elif category_filter in ("animation", "animation:movie"):
            params["with_genres"] = "16"
        elif category_filter in ("anime", "animation:tv"):
            params["with_genres"] = "16"
            params["with_origin_country"] = "JP"

        payload = self._get(path, params)
        raw_results = payload.get("results") or []
        if not isinstance(raw_results, list):
            raise PermanentImportError("TMDB results field is not a list")

        records: list[RawRecord] = []
        for entry in raw_results:
            if not isinstance(entry, dict):
                continue
            if category_filter == "series":
                genre_ids = entry.get("genre_ids") or []
                origin_country = [str(c).upper() for c in (entry.get("origin_country") or [])]
                if "JP" in origin_country and 16 in genre_ids:
                    continue
            annotated = dict(entry)
            annotated.setdefault("media_type", media_kind)
            records.append(annotated)

        total_pages = int(payload.get("total_pages") or 1)
        max_tmdb_pages = min(total_pages, 500)
        if category_filter in ("animation", "animation:movie"):
            next_cursor = PageCursor(page=cursor.page, page_size=20, token="cat:animation:tv")
        elif category_filter == "animation:tv":
            next_cursor = (
                PageCursor(page=cursor.page + 1, page_size=20, token="cat:animation:movie")
                if cursor.page < max_tmdb_pages
                else None
            )
        elif category_filter is not None:
            next_cursor = (
                PageCursor(page=cursor.page + 1, page_size=20, token=token)
                if cursor.page < max_tmdb_pages
                else None
            )
        elif media_kind == "movie":
            next_cursor = PageCursor(page=cursor.page, page_size=20, token="tv")
        elif cursor.page < max_tmdb_pages:
            next_cursor = PageCursor(page=cursor.page + 1, page_size=20, token="movie")
        else:
            next_cursor = None

        return ImportPage(records=records, next_cursor=next_cursor)

    def normalize(self, raw: RawRecord) -> NormalizedItem:
        self._require_configured()
        raw_id = raw.get("id")
        if raw_id is None:
            raise PermanentImportError("TMDB record missing id")

        media_type = str(
            raw.get("media_type")
            or ("tv" if "first_air_date" in raw or "name" in raw else "movie")
        ).lower()
        is_tv = media_type == "tv"

        genres = _genre_ids(raw)
        is_animation = TMDB_ANIMATION_GENRE_ID in genres
        is_jp = _is_japanese_origin(raw)

        if is_tv:
            if is_animation and is_jp:
                category = CategoryCode.ANIMATION
                source_format = "anime_tv"
            elif is_animation:
                category = CategoryCode.ANIMATION
                source_format = "animated_tv"
            else:
                category = CategoryCode.SERIES
                source_format = "tv_series"
            title_ru = str(raw.get("name") or raw.get("original_name") or "").strip()
            title_original = raw.get("original_name") or None
            release_date, release_year = _parse_date(raw.get("first_air_date"))
        else:
            if is_animation and is_jp:
                category = CategoryCode.ANIMATION
                source_format = ANIME_MOVIE_SOURCE_FORMAT
            elif is_animation:
                category = CategoryCode.ANIMATION
                source_format = "animated_movie"
            else:
                category = CategoryCode.MOVIE
                source_format = "movie"
            title_ru = str(raw.get("title") or raw.get("original_title") or "").strip()
            title_original = raw.get("original_title") or None
            release_date, release_year = _parse_date(raw.get("release_date"))

        if not title_ru:
            raise PermanentImportError(f"TMDB record {raw_id} has no title")

        vote_avg = raw.get("vote_average")
        rating = (
            round(min(10.0, max(0.0, float(vote_avg))), 1)
            if isinstance(vote_avg, (int, float)) and vote_avg > 0
            else None
        )

        image_url = _full_image_url(raw.get("poster_path"), TMDB_IMAGE_BASE_W500)
        backdrop_url = _full_image_url(raw.get("backdrop_path"), TMDB_IMAGE_BASE_W1280)
        logo_url = _full_image_url(raw.get("logo_path"), TMDB_IMAGE_BASE_W500)
        overview = raw.get("overview")
        description = overview.strip() if isinstance(overview, str) and overview.strip() else None

        return NormalizedItem(
            external_source=self.source,
            external_id=f"{media_type}:{raw_id}",
            category=category,
            title_ru=title_ru[:500],
            title_original=str(title_original).strip()[:500] if title_original else None,
            title_en=str(title_original).strip()[:500] if title_original else None,
            description=description,
            release_date=release_date,
            release_year=release_year,
            image_url=image_url,
            rating=rating,
            logo_url=logo_url,
            backdrop_url=backdrop_url,
            source_format=source_format,
        )

    def search_external(self, query: str, *, limit: int = 10) -> list[NormalizedItem]:
        self._require_configured()
        q = query.strip()
        if not q:
            return []

        capped = max(1, min(limit, 20))
        direct_match = _TMDB_URL_RE.search(q) or _TMDB_TYPED_ID_RE.match(q)
        if direct_match:
            kind = direct_match.group(1).lower()
            item_id = direct_match.group(2)
            rec = dict(self._get(f"/{kind}/{item_id}", {"language": "ru-RU"}))
            rec["media_type"] = kind
            try:
                return [self.normalize(rec)]
            except PermanentImportError:
                return []

        payload = self._get(
            "/search/multi",
            {
                "query": q,
                "language": "ru-RU",
                "include_adult": "false",
                "page": 1,
            },
        )
        raw_results = payload.get("results") or []
        if not isinstance(raw_results, list):
            return []

        items: list[NormalizedItem] = []
        for entry in raw_results:
            if not isinstance(entry, dict):
                continue
            media_type = str(entry.get("media_type") or "").lower()
            if media_type not in ("movie", "tv"):
                continue
            try:
                items.append(self.normalize(entry))
            except PermanentImportError:
                continue
            if len(items) >= capped:
                break
        return items

    def fetch_alt_titles(self, external_id: str) -> str | None:
        if not self._is_configured():
            return None
        match = _TMDB_TYPED_ID_RE.match(external_id.strip())
        if not match:
            return None
        kind = match.group(1).lower()
        item_id = match.group(2)
        try:
            payload = self._get(f"/{kind}/{item_id}/alternative_titles", {})
        except Exception:
            return None
        rows = payload.get("results") if kind == "tv" else payload.get("titles")
        if not isinstance(rows, list):
            return None
        allowed_countries = {"RU", "US", "GB", "JP"}
        seen: list[str] = []
        seen_lower: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            country = str(row.get("iso_3166_1") or "").upper()
            title = str(row.get("title") or "").strip()
            if country not in allowed_countries or not title:
                continue
            key = title.casefold()
            if key not in seen_lower:
                seen_lower.add(key)
                seen.append(title)
            if len(seen) >= 20:
                break
        return " | ".join(seen) if seen else None

    def _require_configured(self) -> None:
        if not self._is_configured():
            raise AdapterNotConfiguredError(
                f"TMDB adapter is not configured: set {TMDB_ACCESS_TOKEN_ENV} or "
                f"{TMDB_API_KEY_ENV}."
            )

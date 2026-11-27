"""AniList (anilist.co) GraphQL import adapter.

Supports bounded popular-scope import and incremental updates via
``updatedAt_greater``. Public AniList catalog queries do not require an API key.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from datetime import date
from typing import Any

import httpx

from app.database.models import CategoryCode
from app.importers.base import (
    ANIME_MOVIE_SOURCE_FORMAT,
    AdapterHealth,
    AdapterHealthStatus,
    ImportAdapter,
    ImportPage,
    NormalizedItem,
    PageCursor,
    PermanentImportError,
    RateLimitInfo,
    RateLimitPolicy,
    RawRecord,
    TransientImportError,
    resolve_outbound_proxy,
)

ANILIST_API_URL = "https://graphql.anilist.co"
ANILIST_API_DOCS_URL = "https://docs.anilist.co"

_ANILIST_URL_RE = re.compile(r"anilist\.co/anime/(\d+)", re.IGNORECASE)
_CYRILLIC_RE = re.compile(r"[а-яёА-ЯЁ]")
_HTML_TAG_RE = re.compile(r"<[^>]+>")

_MEDIA_FIELDS = """
      id
      format
      title {
        romaji
        english
        native
      }
      synonyms
      description(asHtml: false)
      startDate {
        year
        month
        day
      }
      coverImage {
        extraLarge
        large
      }
      bannerImage
      averageScore
      updatedAt
""".strip("\n")

_POPULAR_QUERY = f"""
query ($page: Int!, $perPage: Int!, $sort: [MediaSort]) {{
  Page(page: $page, perPage: $perPage) {{
    pageInfo {{
      currentPage
      hasNextPage
    }}
    media(
      type: ANIME
      format_in: [TV, TV_SHORT, MOVIE, SPECIAL, OVA, ONA]
      sort: $sort
    ) {{
{_MEDIA_FIELDS}
    }}
  }}
}}
""".strip()

_SEARCH_QUERY = f"""
query ($page: Int!, $perPage: Int!, $search: String, $id: Int) {{
  Page(page: $page, perPage: $perPage) {{
    media(
      type: ANIME
      format_in: [TV, TV_SHORT, MOVIE, SPECIAL, OVA, ONA]
      search: $search
      id: $id
      sort: [SEARCH_MATCH, POPULARITY_DESC]
    ) {{
{_MEDIA_FIELDS}
    }}
  }}
}}
""".strip()


def _clean_description(raw_text: str | None) -> str | None:
    if not raw_text:
        return None
    text = _HTML_TAG_RE.sub(" ", html.unescape(raw_text))
    cleaned = " ".join(text.split())
    return cleaned or None


def _parse_start_date(value: dict[str, Any] | None) -> tuple[date | None, int | None]:
    if not isinstance(value, dict):
        return None, None
    year = value.get("year")
    month = value.get("month")
    day = value.get("day")
    if not isinstance(year, int) or year < 1800 or year > 2100:
        return None, None
    if isinstance(month, int) and isinstance(day, int):
        try:
            return date(year, month, day), year
        except ValueError:
            return None, year
    return None, year


def _pick_russian_title(title_obj: dict[str, Any], synonyms: list[Any]) -> str | None:
    for syn in synonyms:
        if isinstance(syn, str) and syn.strip() and _CYRILLIC_RE.search(syn):
            return syn.strip()
    for key in ("english", "romaji", "native"):
        candidate = title_obj.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


class AniListAdapter(ImportAdapter):
    """AniList GraphQL adapter (anime TV/OVA/ONA/specials and anime_movie)."""

    source = "anilist"
    # AniList documents 30-90 requests/minute; 1 call/second stays well below it.
    rate_limit_policy = RateLimitPolicy(min_interval_seconds=1.0)

    def __init__(
        self,
        *,
        transport: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._transport = transport
        self._timeout = timeout

    def health(self) -> AdapterHealth:
        return AdapterHealth(
            source=self.source,
            status=AdapterHealthStatus.AVAILABLE,
            detail="AniList GraphQL API готов к работе (ключи не требуются).",
        )

    def _post_graphql(self, query: str, variables: dict[str, Any]) -> tuple[dict[str, Any], RateLimitInfo | None]:
        if self._transport is not None:
            return self._transport(query, variables), None

        try:
            with httpx.Client(trust_env=False, timeout=self._timeout) as client:
                response = client.post(
                    ANILIST_API_URL,
                    json={"query": query, "variables": variables},
                    headers={"Accept": "application/json", "Content-Type": "application/json"},
                )
        except httpx.HTTPError as exc:
            proxy = resolve_outbound_proxy()
            if proxy:
                try:
                    with httpx.Client(proxy=proxy, trust_env=False, timeout=self._timeout) as client:
                        response = client.post(
                            ANILIST_API_URL,
                            json={"query": query, "variables": variables},
                            headers={"Accept": "application/json", "Content-Type": "application/json"},
                        )
                except httpx.HTTPError as proxy_exc:
                    raise TransientImportError(f"AniList network error: {proxy_exc}") from proxy_exc
            else:
                raise TransientImportError(f"AniList network error: {exc}") from exc

        rate_info = self._parse_rate_limit(response.headers)
        if response.status_code == 429 or response.status_code >= 500:
            raise TransientImportError(
                f"AniList temporary HTTP {response.status_code}: {response.text[:200]}"
            )
        if response.status_code >= 400:
            raise PermanentImportError(
                f"AniList HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise PermanentImportError(f"AniList invalid JSON response: {exc}") from exc
        if not isinstance(payload, dict):
            raise PermanentImportError("AniList response is not a JSON object")
        return payload, rate_info

    @staticmethod
    def _parse_rate_limit(headers: httpx.Headers) -> RateLimitInfo | None:
        limit = headers.get("X-RateLimit-Limit")
        remaining = headers.get("X-RateLimit-Remaining")
        if limit is None and remaining is None:
            return None
        return RateLimitInfo(
            limit=int(limit) if limit and limit.isdigit() else None,
            remaining=int(remaining) if remaining and remaining.isdigit() else None,
        )

    def enumerate_pages(self, cursor: PageCursor) -> ImportPage:
        per_page = min(cursor.page_size, 50)
        variables: dict[str, Any] = {
            "page": cursor.page,
            "perPage": per_page,
            "sort": ["POPULARITY_DESC", "ID"],
        }
        since_ts: int | None = None
        if cursor.token and cursor.token.startswith("since:"):
            raw_ts = cursor.token.split(":", 1)[1].strip()
            if raw_ts.isdigit():
                since_ts = int(raw_ts)
                variables["sort"] = ["UPDATED_TIME_DESC", "ID"]

        payload, rate_info = self._post_graphql(_POPULAR_QUERY, variables)
        if payload.get("errors"):
            raise PermanentImportError(f"AniList GraphQL errors: {payload['errors']}")

        page_data = (payload.get("data") or {}).get("Page")
        if not isinstance(page_data, dict):
            raise PermanentImportError("AniList response missing data.Page")

        records = page_data.get("media") or []
        if not isinstance(records, list):
            raise PermanentImportError("AniList Page.media is not a list")

        page_info = page_data.get("pageInfo") or {}
        has_next = bool(page_info.get("hasNextPage"))

        if since_ts is not None:
            filtered: list[dict[str, Any]] = []
            reached_older = False
            for rec in records:
                updated_at = rec.get("updatedAt") if isinstance(rec, dict) else None
                if isinstance(updated_at, int) and updated_at < since_ts:
                    reached_older = True
                    continue
                filtered.append(rec)
            records = filtered
            if reached_older:
                has_next = False

        next_cursor = (
            PageCursor(page=cursor.page + 1, page_size=per_page, token=cursor.token)
            if has_next
            else None
        )
        return ImportPage(records=records, next_cursor=next_cursor, rate_limit=rate_info)

    def normalize(self, raw: RawRecord) -> NormalizedItem:
        raw_id = raw.get("id")
        if raw_id is None:
            raise PermanentImportError("AniList record missing id")

        title_obj = raw.get("title") or {}
        if not isinstance(title_obj, dict):
            title_obj = {}
        synonyms = raw.get("synonyms") or []
        if not isinstance(synonyms, list):
            synonyms = []

        title_ru = _pick_russian_title(title_obj, synonyms)
        if not title_ru:
            raise PermanentImportError(f"AniList record {raw_id} has no usable title")

        title_original = (
            title_obj.get("native") or title_obj.get("romaji") or None
        )
        title_en = title_obj.get("english") or title_obj.get("romaji") or None

        format_raw = str(raw.get("format") or "").upper()
        if format_raw == "MOVIE":
            category = CategoryCode.ANIMATION
            source_format = ANIME_MOVIE_SOURCE_FORMAT
        else:
            category = CategoryCode.ANIME
            source_format = format_raw.lower() if format_raw else "tv"

        release_date, release_year = _parse_start_date(raw.get("startDate"))
        cover = raw.get("coverImage") or {}
        image_url = None
        if isinstance(cover, dict):
            image_url = cover.get("extraLarge") or cover.get("large") or None

        backdrop_url = raw.get("bannerImage") or None
        score = raw.get("averageScore")
        rating = round(float(score) / 10.0, 1) if isinstance(score, (int, float)) and score > 0 else None

        return NormalizedItem(
            external_source=self.source,
            external_id=str(raw_id),
            category=category,
            title_ru=title_ru[:500],
            title_original=str(title_original).strip()[:500] if title_original else None,
            title_en=str(title_en).strip()[:500] if title_en else None,
            description=_clean_description(raw.get("description")),
            release_date=release_date,
            release_year=release_year,
            image_url=image_url,
            rating=rating,
            backdrop_url=backdrop_url,
            source_format=source_format,
        )

    def search_external(self, query: str, *, limit: int = 10) -> list[NormalizedItem]:
        q = query.strip()
        if not q:
            return []

        capped = max(1, min(limit, 25))
        url_match = _ANILIST_URL_RE.search(q)
        variables: dict[str, Any] = {"page": 1, "perPage": capped}
        if url_match:
            variables["id"] = int(url_match.group(1))
        elif q.isdigit():
            variables["id"] = int(q)
        else:
            variables["search"] = q

        payload, _ = self._post_graphql(_SEARCH_QUERY, variables)
        if payload.get("errors"):
            raise PermanentImportError(f"AniList GraphQL errors: {payload['errors']}")

        page_data = (payload.get("data") or {}).get("Page")
        records = page_data.get("media") if isinstance(page_data, dict) else []
        if not isinstance(records, list):
            return []

        items: list[NormalizedItem] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            try:
                items.append(self.normalize(rec))
            except PermanentImportError:
                continue
            if len(items) >= capped:
                break
        return items

"""MangaDex (api.mangadex.org) import adapter (manga, manhwa, manhua, comics).

Supports bounded popular-scope import, incremental updates via ``updatedAt``,
live search by title or MangaDex URL/UUID, and Russian localization when
available. Public MangaDex catalog queries do not require an API key.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import httpx

from app.database.models import CategoryCode
from app.importers.base import (
    AdapterHealth,
    AdapterHealthStatus,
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

MANGADEX_API_BASE_URL = "https://api.mangadex.org"
MANGADEX_API_DOCS_URL = "https://api.mangadex.org/docs/"
MANGADEX_COVER_BASE_URL = "https://uploads.mangadex.org/covers"
MANGADEX_MAX_OFFSET = 10000

_USER_AGENT = "MediaVault/1.0 (local-catalog)"
_MANGADEX_URL_RE = re.compile(
    r"mangadex\.org/(?:title|manga)/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.IGNORECASE,
)
_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
_CYRILLIC_RE = re.compile(r"[а-яёА-ЯЁ]")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _clean_description(raw_desc: dict[str, Any] | str | None) -> str | None:
    if isinstance(raw_desc, dict):
        chosen = raw_desc.get("ru") or raw_desc.get("en")
        if not chosen:
            for val in raw_desc.values():
                if isinstance(val, str) and val.strip():
                    chosen = val
                    break
    elif isinstance(raw_desc, str):
        chosen = raw_desc
    else:
        chosen = None

    if not isinstance(chosen, str) or not chosen.strip():
        return None

    text = html.unescape(chosen)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = re.sub(r"\*{1,3}|_{1,2}|`", "", text)
    cleaned = " ".join(text.split())
    return cleaned or None


def _collect_lang_titles(
    title_obj: dict[str, Any], alt_titles: list[Any]
) -> tuple[dict[str, list[str]], list[str]]:
    by_lang: dict[str, list[str]] = {}
    all_titles: list[str] = []

    def _add(lang: str, val: Any) -> None:
        if not isinstance(val, str):
            return
        cleaned = val.strip()
        if not cleaned:
            return
        norm_lang = lang.lower()
        by_lang.setdefault(norm_lang, [])
        if cleaned not in by_lang[norm_lang]:
            by_lang[norm_lang].append(cleaned)
        if cleaned not in all_titles:
            all_titles.append(cleaned)

    for lang, val in title_obj.items():
        _add(str(lang), val)

    for entry in alt_titles:
        if isinstance(entry, dict):
            for lang, val in entry.items():
                _add(str(lang), val)

    return by_lang, all_titles


def _pick_titles(
    title_obj: dict[str, Any],
    alt_titles: list[Any],
    original_language: str | None,
) -> tuple[str | None, str | None, str | None, str | None]:
    by_lang, all_titles = _collect_lang_titles(title_obj, alt_titles)
    if not all_titles:
        return None, None, None, None

    # Prefer Russian title (explicit "ru" or any Cyrillic alt title).
    title_ru: str | None = None
    if by_lang.get("ru"):
        title_ru = by_lang["ru"][0]
    if not title_ru:
        for candidate in all_titles:
            if _CYRILLIC_RE.search(candidate):
                title_ru = candidate
                break

    title_en: str | None = None
    for key in ("en", "ja-ro", "ko-ro", "zh-ro"):
        if by_lang.get(key):
            title_en = by_lang[key][0]
            break

    if not title_ru:
        title_ru = title_en or all_titles[0]

    title_original: str | None = None
    orig_lang = (original_language or "").strip().lower()
    if orig_lang and by_lang.get(orig_lang):
        title_original = by_lang[orig_lang][0]
    if not title_original:
        for key in ("ja", "ko", "zh", "zh-hk", "ja-ro", "ko-ro", "en"):
            if by_lang.get(key):
                title_original = by_lang[key][0]
                break
    if not title_original:
        title_original = all_titles[0]

    alts = [t for t in all_titles if t != title_ru][:15]
    alt_titles_str = " | ".join(alts) if alts else None
    return title_ru, title_original, title_en, alt_titles_str


def _detect_source_format(attributes: dict[str, Any]) -> str:
    tags = attributes.get("tags") or []
    tag_names: set[str] = set()
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, dict):
                name_obj = (tag.get("attributes") or {}).get("name") or {}
                if isinstance(name_obj, dict):
                    en_name = name_obj.get("en")
                    if isinstance(en_name, str):
                        tag_names.add(en_name.strip().lower())

    orig_lang = str(attributes.get("originalLanguage") or "").strip().lower()
    if "oneshot" in tag_names:
        return "one_shot"
    if "doujinshi" in tag_names:
        return "doujinshi"
    if orig_lang == "ko":
        return "manhwa"
    if orig_lang in ("zh", "zh-hk"):
        return "manhua"
    if orig_lang == "ja":
        return "manga"
    if "web comic" in tag_names:
        return "web_comic"
    return "comic"


def _extract_cover_url(manga_id: str, relationships: list[Any]) -> str | None:
    if not isinstance(relationships, list):
        return None
    for rel in relationships:
        if not isinstance(rel, dict) or rel.get("type") != "cover_art":
            continue
        attrs = rel.get("attributes") or {}
        if isinstance(attrs, dict):
            file_name = attrs.get("fileName")
            if isinstance(file_name, str) and file_name.strip():
                return f"{MANGADEX_COVER_BASE_URL}/{manga_id}/{file_name.strip()}.512.jpg"
    return None


def _parse_updated_timestamp(value: Any) -> int | None:
    if isinstance(value, int):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return int(dt.timestamp())
    except ValueError:
        return None


def _extract_rating(stats: Any) -> float | None:
    if not isinstance(stats, dict):
        return None
    rating_obj = stats.get("rating") or {}
    if not isinstance(rating_obj, dict):
        return None
    raw_val = rating_obj.get("bayesian")
    if not isinstance(raw_val, (int, float)) or raw_val <= 0:
        raw_val = rating_obj.get("average")
    if isinstance(raw_val, (int, float)) and raw_val > 0:
        return max(0.0, min(10.0, round(float(raw_val), 1)))
    return None


class MangaDexAdapter(ImportAdapter):
    """MangaDex REST v5 adapter for manga, manhwa, manhua, and webcomics."""

    source = "mangadex"
    # MangaDex allows up to ~5 requests/second globally; 0.35s keeps bursts gentle.
    rate_limit_policy = RateLimitPolicy(min_interval_seconds=0.35)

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
            detail="MangaDex API готов к работе (ключи не требуются, манга/манхва/комиксы).",
        )

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        req_params = params or {}
        if self._transport is not None:
            return self._transport(path, req_params)

        url = f"{MANGADEX_API_BASE_URL}{path}"
        headers = {"Accept": "application/json", "User-Agent": _USER_AGENT}
        response: httpx.Response | None = None

        proxy = resolve_outbound_proxy()
        if proxy:
            try:
                with httpx.Client(proxy=proxy, trust_env=False, timeout=self._timeout) as client:
                    response = client.get(url, params=req_params, headers=headers)
            except httpx.HTTPError:
                response = None

        if response is None:
            try:
                with httpx.Client(trust_env=False, timeout=self._timeout) as client:
                    response = client.get(url, params=req_params, headers=headers)
            except httpx.HTTPError as exc:
                raise TransientImportError(f"MangaDex network error: {exc}") from exc

        if response.status_code == 429 or response.status_code >= 500:
            raise TransientImportError(
                f"MangaDex temporary HTTP {response.status_code}: {response.text[:200]}"
            )
        if response.status_code >= 400:
            raise PermanentImportError(
                f"MangaDex HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise PermanentImportError(f"MangaDex invalid JSON response: {exc}") from exc
        if not isinstance(payload, dict):
            raise PermanentImportError("MangaDex response is not a JSON object")
        return payload

    def _attach_statistics(self, records: list[dict[str, Any]]) -> None:
        ids = [
            str(rec.get("id")).strip()
            for rec in records
            if isinstance(rec, dict) and rec.get("id")
        ]
        if not ids:
            return
        try:
            stats_payload = self._get("/statistics/manga", {"manga[]": ids[:100]})
        except Exception:
            return
        stats_map = stats_payload.get("statistics")
        if not isinstance(stats_map, dict):
            return
        for rec in records:
            if not isinstance(rec, dict):
                continue
            mid = str(rec.get("id") or "")
            if mid in stats_map and isinstance(stats_map[mid], dict):
                rec["_statistics"] = stats_map[mid]

    def enumerate_pages(self, cursor: PageCursor) -> ImportPage:
        limit = min(cursor.page_size, 100)
        offset = (cursor.page - 1) * limit
        if offset >= MANGADEX_MAX_OFFSET:
            return ImportPage(records=[], next_cursor=None)

        params: dict[str, Any] = {
            "limit": min(limit, MANGADEX_MAX_OFFSET - offset),
            "offset": offset,
            "includes[]": ["cover_art"],
            "contentRating[]": ["safe", "suggestive"],
        }

        since_ts: int | None = None
        if cursor.token and cursor.token.startswith("since:"):
            raw_ts = cursor.token.split(":", 1)[1].strip()
            if raw_ts.isdigit():
                since_ts = int(raw_ts)
                params["order[updatedAt]"] = "desc"
        if since_ts is None:
            params["order[followedCount]"] = "desc"

        payload = self._get("/manga", params)
        raw_records = payload.get("data") or []
        if not isinstance(raw_records, list):
            raise PermanentImportError("MangaDex response missing data list")

        records: list[dict[str, Any]] = [dict(r) for r in raw_records if isinstance(r, dict)]
        reached_older = False
        if since_ts is not None:
            filtered: list[dict[str, Any]] = []
            for rec in records:
                attrs = rec.get("attributes") or {}
                updated_ts = _parse_updated_timestamp(
                    attrs.get("updatedAt") if isinstance(attrs, dict) else None
                )
                if updated_ts is not None and updated_ts < since_ts:
                    reached_older = True
                    continue
                filtered.append(rec)
            records = filtered

        self._attach_statistics(records)

        total = payload.get("total")
        total_int = int(total) if isinstance(total, int) else (offset + len(raw_records))
        has_next = (
            not reached_older
            and bool(raw_records)
            and (offset + limit) < min(total_int, MANGADEX_MAX_OFFSET)
        )
        next_cursor = (
            PageCursor(page=cursor.page + 1, page_size=limit, token=cursor.token)
            if has_next
            else None
        )
        return ImportPage(records=records, next_cursor=next_cursor)

    def normalize(self, raw: RawRecord) -> NormalizedItem:
        raw_id = raw.get("id")
        if not raw_id:
            raise PermanentImportError("MangaDex record missing id")
        manga_id = str(raw_id).strip()

        attributes = raw.get("attributes") or {}
        if not isinstance(attributes, dict):
            attributes = {}

        title_obj = attributes.get("title") or {}
        if not isinstance(title_obj, dict):
            title_obj = {}
        alt_titles_raw = attributes.get("altTitles") or []
        if not isinstance(alt_titles_raw, list):
            alt_titles_raw = []

        orig_lang = attributes.get("originalLanguage")
        title_ru, title_original, title_en, alt_titles_str = _pick_titles(
            title_obj,
            alt_titles_raw,
            str(orig_lang) if orig_lang else None,
        )
        if not title_ru:
            raise PermanentImportError(f"MangaDex record {manga_id} has no usable title")

        raw_year = attributes.get("year")
        release_year = (
            raw_year if isinstance(raw_year, int) and 1800 <= raw_year <= 2100 else None
        )

        image_url = _extract_cover_url(manga_id, raw.get("relationships") or [])
        rating = _extract_rating(raw.get("_statistics"))
        source_format = _detect_source_format(attributes)
        raw_pub_status = attributes.get("status")
        publication_status = (
            raw_pub_status.strip().lower()[:32]
            if isinstance(raw_pub_status, str) and raw_pub_status.strip()
            else None
        )

        return NormalizedItem(
            external_source=self.source,
            external_id=manga_id,
            category=CategoryCode.MANGA,
            title_ru=title_ru[:500],
            title_original=title_original[:500] if title_original else None,
            title_en=title_en[:500] if title_en else None,
            alt_titles=alt_titles_str,
            description=_clean_description(attributes.get("description")),
            release_year=release_year,
            image_url=image_url,
            rating=rating,
            source_format=source_format,
            publication_status=publication_status,
        )

    def search_external(self, query: str, *, limit: int = 10) -> list[NormalizedItem]:
        q = query.strip()
        if not q:
            return []

        capped = max(1, min(limit, 25))
        url_match = _MANGADEX_URL_RE.search(q)
        direct_id: str | None = None
        if url_match:
            direct_id = url_match.group(1).lower()
        elif _UUID_RE.fullmatch(q):
            direct_id = q.lower()

        records: list[dict[str, Any]] = []
        if direct_id:
            payload = self._get(f"/manga/{direct_id}", {"includes[]": ["cover_art"]})
            rec = payload.get("data")
            if isinstance(rec, dict):
                records = [dict(rec)]
        else:
            payload = self._get(
                "/manga",
                {
                    "title": q,
                    "limit": capped,
                    "offset": 0,
                    "includes[]": ["cover_art"],
                    "contentRating[]": ["safe", "suggestive"],
                    "order[relevance]": "desc",
                },
            )
            raw_records = payload.get("data") or []
            if isinstance(raw_records, list):
                records = [dict(r) for r in raw_records if isinstance(r, dict)]

        self._attach_statistics(records)

        items: list[NormalizedItem] = []
        for rec in records:
            try:
                items.append(self.normalize(rec))
            except PermanentImportError:
                continue
            if len(items) >= capped:
                break
        return items

    def fetch_statuses_by_ids(self, ids: list[str]) -> dict[str, str]:
        """Fetch ``attributes.status`` for a list of MangaDex UUIDs in batches of 100."""
        clean_ids = [str(mid).strip().lower() for mid in ids if mid and _UUID_RE.fullmatch(str(mid).strip())]
        if not clean_ids:
            return {}

        statuses: dict[str, str] = {}
        for idx in range(0, len(clean_ids), 100):
            batch = clean_ids[idx : idx + 100]
            payload = self._get(
                "/manga",
                {
                    "ids[]": batch,
                    "limit": len(batch),
                    "contentRating[]": ["safe", "suggestive", "erotica", "pornographic"],
                },
            )
            raw_records = payload.get("data") or []
            if not isinstance(raw_records, list):
                continue
            for rec in raw_records:
                if not isinstance(rec, dict):
                    continue
                mid = str(rec.get("id") or "").strip().lower()
                attrs = rec.get("attributes") or {}
                raw_status = attrs.get("status") if isinstance(attrs, dict) else None
                if mid and isinstance(raw_status, str) and raw_status.strip():
                    statuses[mid] = raw_status.strip().lower()[:32]
        return statuses

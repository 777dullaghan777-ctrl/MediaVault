"""Steam Store (store.steampowered.com) import adapter (PC games only, Russian localization)."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from typing import Any

import httpx

from app.database.models import CategoryCode
from app.importers.base import (
    PC_PLATFORM_SLUG,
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
    pc_game_eligibility,
    resolve_outbound_proxy,
)

STEAM_SEARCH_URL = "https://store.steampowered.com/search/results/"
STEAM_APPDETAILS_URL = "https://store.steampowered.com/api/appdetails"
STEAM_BROWSE_URL = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1"
STEAM_CDN_BASE = "https://shared.fastly.steamstatic.com/store_item_assets"

_ROW_RE = re.compile(
    r'<a\b[^>]*data-ds-appid="(?P<appid>[^"]+)"[^>]*>(?P<body>.*?)</a>',
    re.DOTALL | re.IGNORECASE,
)
_CAPSULE_IMG_RE = re.compile(r'<img\b[^>]*src="([^"]+)"', re.IGNORECASE)
_TITLE_RE = re.compile(r'<span class="title">(.*?)</span>', re.DOTALL | re.IGNORECASE)
_RELEASED_RE = re.compile(
    r'<div class="search_released[^"]*">(.*?)</div>',
    re.DOTALL | re.IGNORECASE,
)
_REVIEW_PCT_RE = re.compile(r'data-tooltip-html="[^"]*?(\d{1,3})%', re.IGNORECASE)
_PLATFORM_IMG_RE = re.compile(r'class="platform_img\s+(win|mac|linux)"', re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_DLC_TITLE_RE = re.compile(
    r"\b(dlc|expansion\s+pack|season\s+pass|soundtrack|artbook|upgrade\s+pack)\b",
    re.IGNORECASE,
)
_APPID_URL_RE = re.compile(r"store\.steampowered\.com/app/(\d+)", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2}|2100)\b")

_MONTHS: dict[str, int] = {
    # Russian abbreviated & full month names
    "янв": 1,
    "января": 1,
    "фев": 2,
    "февр": 2,
    "февраля": 2,
    "мар": 3,
    "марта": 3,
    "апр": 4,
    "апреля": 4,
    "май": 5,
    "мая": 5,
    "июн": 6,
    "июня": 6,
    "июл": 7,
    "июля": 7,
    "авг": 8,
    "августа": 8,
    "сен": 9,
    "сент": 9,
    "сентября": 9,
    "окт": 10,
    "октября": 10,
    "ноя": 11,
    "нояб": 11,
    "ноября": 11,
    "дек": 12,
    "декабря": 12,
    # English abbreviated & full month names
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_EXCLUDED_APP_TYPES = {"dlc", "music", "demo", "mod", "advertising"}


def _clean_text(raw_text: Any) -> str | None:
    if not isinstance(raw_text, str) or not raw_text.strip():
        return None
    text = _HTML_TAG_RE.sub(" ", html.unescape(raw_text))
    cleaned = " ".join(text.split())
    return cleaned or None


def _parse_steam_date(value: Any) -> tuple[date | None, int | None]:
    if not isinstance(value, str) or not value.strip():
        return None, None
    raw = " ".join(value.strip().split())
    # ISO format e.g. "2020-12-09"
    if len(raw) >= 10 and raw[4:5] == "-" and raw[7:8] == "-":
        try:
            parsed = date.fromisoformat(raw[:10])
            return parsed, parsed.year
        except ValueError:
            pass

    # Russian format like "21 авг. 2012 г." or "9 дек. 2020 г."
    ru_match = re.match(
        r"^(\d{1,2})\s+([а-яёa-z]+)\.?\s+(\d{4})(?:\s*г\.?)?$",
        raw,
        re.IGNORECASE,
    )
    if ru_match:
        day = int(ru_match.group(1))
        month_key = ru_match.group(2).lower()
        year = int(ru_match.group(3))
        month = _MONTHS.get(month_key) or _MONTHS.get(month_key[:3])
        if month and 1800 <= year <= 2100:
            try:
                return date(year, month, day), year
            except ValueError:
                return None, year

    # English format like "15 May, 2020" or "Dec 9, 2020"
    en_match = re.match(
        r"^([a-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})$",
        raw,
        re.IGNORECASE,
    )
    if en_match:
        month_key = en_match.group(1).lower()
        day = int(en_match.group(2))
        year = int(en_match.group(3))
        month = _MONTHS.get(month_key) or _MONTHS.get(month_key[:3])
        if month and 1800 <= year <= 2100:
            try:
                return date(year, month, day), year
            except ValueError:
                return None, year

    year_match = _YEAR_RE.search(raw)
    if year_match:
        year = int(year_match.group(1))
        if 1800 <= year <= 2100:
            return None, year
    return None, None


class SteamAdapter(ImportAdapter):
    """Steam Store public API adapter (PC games only, Russian metadata)."""

    source = "steam"
    rate_limit_policy = RateLimitPolicy(min_interval_seconds=0.5)
    eligibility = staticmethod(pc_game_eligibility)

    def __init__(
        self,
        *,
        search_transport: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        details_transport: Callable[[str], dict[str, Any]] | None = None,
        timeout: float = 15.0,
    ) -> None:
        self._search_transport = search_transport
        self._details_transport = details_transport
        self._timeout = timeout

    def health(self) -> AdapterHealth:
        return AdapterHealth(
            source=self.source,
            status=AdapterHealthStatus.AVAILABLE,
            detail="Steam Store API готов к работе (ключи не требуются, русский язык).",
        )

    def _get_json(self, url: str, params: dict[str, Any], headers: dict[str, str]) -> httpx.Response:
        proxy = resolve_outbound_proxy()
        if proxy:
            try:
                with httpx.Client(proxy=proxy, trust_env=False, timeout=self._timeout) as client:
                    return client.get(url, params=params, headers=headers)
            except httpx.HTTPError:
                pass
        with httpx.Client(trust_env=False, timeout=self._timeout) as client:
            return client.get(url, params=params, headers=headers)

    def _fetch_search(self, params: dict[str, Any]) -> dict[str, Any]:
        if self._search_transport is not None:
            return self._search_transport(params)
        try:
            response = self._get_json(
                STEAM_SEARCH_URL,
                params,
                {"Accept": "application/json", "Accept-Language": "ru-RU,ru;q=0.9"},
            )
        except httpx.HTTPError as exc:
            raise TransientImportError(f"Steam search network error: {exc}") from exc

        if response.status_code == 429 or response.status_code >= 500:
            raise TransientImportError(
                f"Steam search temporary HTTP {response.status_code}: {response.text[:200]}"
            )
        if response.status_code >= 400:
            raise PermanentImportError(
                f"Steam search HTTP {response.status_code}: {response.text[:200]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise PermanentImportError(f"Steam search invalid JSON response: {exc}") from exc
        if not isinstance(payload, dict):
            raise PermanentImportError("Steam search response is not a JSON object")
        return payload

    def _fetch_details(self, appid: str) -> dict[str, Any]:
        if self._details_transport is not None:
            raw_payload = self._details_transport(appid)
        else:
            try:
                response = self._get_json(
                    STEAM_APPDETAILS_URL,
                    {"appids": appid, "l": "russian", "cc": "us"},
                    {"Accept": "application/json"},
                )
            except httpx.HTTPError:
                return {}
            if response.status_code >= 400:
                return {}
            try:
                raw_payload = response.json()
            except ValueError:
                return {}

        if not isinstance(raw_payload, dict):
            return {}
        entry = raw_payload.get(str(appid))
        if isinstance(entry, dict):
            if not entry.get("success"):
                return {}
            data = entry.get("data")
            return data if isinstance(data, dict) else {}
        return raw_payload

    @staticmethod
    def _parse_browse_item(item: dict[str, Any]) -> dict[str, Any]:
        """Convert a store_item from Steam IStoreBrowseService/GetItems/v1 into details dict."""
        appid = str(item.get("appid") or item.get("id") or "")
        item_type_code = item.get("type")
        item_type = "game" if item_type_code in (0, None) else "dlc"

        assets = item.get("assets") or {}
        fmt = assets.get("asset_url_format") or f"steam/apps/{appid}/${{FILENAME}}"

        def _asset_url(rel_path: Any) -> str | None:
            if not isinstance(rel_path, str) or not rel_path.strip():
                return None
            clean_rel = rel_path.strip().lstrip("/")
            if "${FILENAME}" in fmt:
                resolved = fmt.replace("${FILENAME}", clean_rel)
            else:
                resolved = f"{fmt.rstrip('/')}/{clean_rel}"
            return f"{STEAM_CDN_BASE}/{resolved.lstrip('/')}"

        header_image = (
            _asset_url(assets.get("header"))
            or _asset_url(assets.get("main_capsule"))
            or _asset_url(assets.get("small_capsule"))
            or _asset_url(assets.get("library_capsule"))
        )
        background = (
            _asset_url(assets.get("library_hero"))
            or _asset_url(assets.get("raw_page_background"))
            or _asset_url(assets.get("page_background"))
        )

        screenshots_obj = item.get("screenshots") or {}
        raw_shots = list(screenshots_obj.get("all_ages_screenshots") or []) + list(
            screenshots_obj.get("mature_content_screenshots") or []
        )
        raw_shots.sort(key=lambda s: s.get("ordinal", 999) if isinstance(s, dict) else 999)
        screenshots: list[dict[str, str]] = []
        for shot in raw_shots:
            if not isinstance(shot, dict):
                continue
            filename = shot.get("filename")
            if isinstance(filename, str) and filename.strip():
                screenshots.append(
                    {"path_full": f"{STEAM_CDN_BASE}/{filename.strip().lstrip('/')}"}
                )

        release_date_str: str | None = None
        ts = (item.get("release") or {}).get("steam_release_date")
        if isinstance(ts, int) and ts > 0:
            try:
                release_date_str = datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
            except (OverflowError, OSError, ValueError):
                release_date_str = None

        review_pct = ((item.get("reviews") or {}).get("summary_filtered") or {}).get(
            "percent_positive"
        )
        review_rating: float | None = None
        if isinstance(review_pct, (int, float)) and 0 < review_pct <= 100:
            review_rating = round(float(review_pct) / 10.0, 1)

        basic_info = item.get("basic_info") or {}
        return {
            "name": item.get("name"),
            "type": item_type,
            "short_description": basic_info.get("short_description"),
            "header_image": header_image,
            "background": background,
            "screenshots": screenshots,
            "release_date": {"date": release_date_str} if release_date_str else {},
            "review_rating": review_rating,
        }

    def _fetch_browse_items(self, appids: list[str]) -> dict[str, dict[str, Any]]:
        """Batch fetch Steam store metadata via IStoreBrowseService/GetItems/v1."""
        numeric_ids = [{"appid": int(a)} for a in appids if a.isdigit()]
        if not numeric_ids:
            return {}
        input_payload = {
            "ids": numeric_ids,
            "context": {"language": "russian", "country_code": "US"},
            "data_request": {
                "include_assets": True,
                "include_release": True,
                "include_platforms": True,
                "include_screenshots": True,
                "include_reviews": True,
                "include_basic_info": True,
            },
        }
        try:
            response = self._get_json(
                STEAM_BROWSE_URL,
                {"input_json": json.dumps(input_payload, separators=(",", ":"))},
                {"Accept": "application/json"},
            )
        except httpx.HTTPError:
            return {}
        if response.status_code >= 400:
            return {}
        try:
            payload = response.json()
        except ValueError:
            return {}
        if not isinstance(payload, dict):
            return {}
        store_items = (payload.get("response") or {}).get("store_items") or []
        result: dict[str, dict[str, Any]] = {}
        for item in store_items:
            if not isinstance(item, dict):
                continue
            item_appid = str(item.get("appid") or item.get("id") or "")
            if item_appid:
                result[item_appid] = self._parse_browse_item(item)
        return result

    @staticmethod
    def _parse_search_rows(results_html: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for match in _ROW_RE.finditer(results_html):
            appid_raw = match.group("appid").strip()
            # Bundles look like "123,456"; keep single numeric app IDs only.
            if not appid_raw.isdigit() or appid_raw in seen_ids:
                continue
            seen_ids.add(appid_raw)
            body = match.group("body")

            title_match = _TITLE_RE.search(body)
            title = _clean_text(title_match.group(1)) if title_match else None
            if not title:
                continue

            capsule_match = _CAPSULE_IMG_RE.search(body)
            capsule_image = capsule_match.group(1).strip() if capsule_match else None

            released_match = _RELEASED_RE.search(body)
            released_text = _clean_text(released_match.group(1)) if released_match else None

            review_rating: float | None = None
            review_match = _REVIEW_PCT_RE.search(body)
            if review_match:
                pct = int(review_match.group(1))
                if 0 <= pct <= 100:
                    review_rating = round(pct / 10.0, 1)

            has_pc = bool(_PLATFORM_IMG_RE.search(body))
            rows.append(
                {
                    "appid": appid_raw,
                    "title": title,
                    "capsule_image": capsule_image,
                    "released_text": released_text,
                    "review_rating": review_rating,
                    "platforms": (PC_PLATFORM_SLUG,) if has_pc else (PC_PLATFORM_SLUG,),
                }
            )
        return rows

    def _hydrate_rows(self, parsed_rows: list[dict[str, Any]]) -> list[RawRecord]:
        appids = [row["appid"] for row in parsed_rows]
        details_map: dict[str, dict[str, Any]] = {}
        if appids:
            if self._details_transport is not None:
                for appid in appids:
                    details_map[appid] = self._fetch_details(appid)
            else:
                details_map = self._fetch_browse_items(appids)
                missing_appids = [appid for appid in appids if appid not in details_map]
                if missing_appids:
                    with ThreadPoolExecutor(max_workers=2) as executor:
                        for appid, detail in zip(
                            missing_appids, executor.map(self._fetch_details, missing_appids)
                        ):
                            details_map[appid] = detail

        records: list[RawRecord] = []
        for row in parsed_rows:
            appid = row["appid"]
            detail = details_map.get(appid) or {}
            record: dict[str, Any] = {
                "appid": appid,
                "name": detail.get("name") or row["title"],
                "type": detail.get("type") or "game",
                "short_description": detail.get("short_description"),
                "header_image": detail.get("header_image") or row.get("capsule_image"),
                "background": detail.get("background_raw") or detail.get("background"),
                "screenshots": detail.get("screenshots") or [],
                "metacritic": detail.get("metacritic"),
                "release_date": (detail.get("release_date") or {}).get("date")
                or row["released_text"],
                "review_rating": row["review_rating"]
                if row["review_rating"] is not None
                else detail.get("review_rating"),
                "platforms": row["platforms"],
            }
            records.append(record)
        return records

    def enumerate_pages(self, cursor: PageCursor) -> ImportPage:
        count = min(max(cursor.page_size, 1), 25)
        start = (cursor.page - 1) * count
        params: dict[str, Any] = {
            "query": "",
            "start": start,
            "count": count,
            "category1": 998,
            "l": "russian",
            "cc": "us",
            "infinite": 1,
        }
        if cursor.token and cursor.token.startswith("since:"):
            params["sort_by"] = "Released_DESC"

        payload = self._fetch_search(params)
        results_html = payload.get("results_html")
        if not isinstance(results_html, str):
            raise PermanentImportError("Steam search response missing results_html")

        parsed_rows = self._parse_search_rows(results_html)[: cursor.page_size]
        records = self._hydrate_rows(parsed_rows)

        total_count = int(payload.get("total_count") or 0)
        next_cursor = (
            PageCursor(page=cursor.page + 1, page_size=cursor.page_size, token=cursor.token)
            if records and (start + len(records) < total_count)
            else None
        )
        return ImportPage(records=records, next_cursor=next_cursor)

    def search_external(self, query: str, *, limit: int = 10) -> list[NormalizedItem]:
        q = query.strip()
        if not q:
            return []

        capped = max(1, min(limit, 20))
        direct_appid: str | None = q if q.isdigit() else None
        parsed_rows: list[dict[str, Any]] = []
        if url_match := _APPID_URL_RE.search(q):
            direct_appid = url_match.group(1)
            parsed_rows.append(
                {
                    "appid": direct_appid,
                    "title": None,
                    "capsule_image": None,
                    "released_text": None,
                    "review_rating": None,
                    "platforms": (PC_PLATFORM_SLUG,),
                }
            )
        else:
            payload = self._fetch_search(
                {
                    "term": q,
                    "start": 0,
                    "count": capped,
                    "category1": 998,
                    "l": "russian",
                    "cc": "us",
                    "infinite": 1,
                }
            )
            results_html = payload.get("results_html")
            if isinstance(results_html, str):
                parsed_rows = self._parse_search_rows(results_html)
            if direct_appid and all(r["appid"] != direct_appid for r in parsed_rows):
                parsed_rows.insert(
                    0,
                    {
                        "appid": direct_appid,
                        "title": None,
                        "capsule_image": None,
                        "released_text": None,
                        "review_rating": None,
                        "platforms": (PC_PLATFORM_SLUG,),
                    },
                )

        records = self._hydrate_rows(parsed_rows[:capped])
        items: list[NormalizedItem] = []
        for rec in records:
            try:
                item = self.normalize(rec)
            except PermanentImportError:
                continue
            if self.eligibility(item):
                items.append(item)
            if len(items) >= capped:
                break
        return items

    def normalize(self, raw: RawRecord) -> NormalizedItem:
        appid = raw.get("appid")
        if appid is None or str(appid).strip() == "":
            raise PermanentImportError("Steam record missing appid")
        appid_str = str(appid).strip()

        title = _clean_text(raw.get("name"))
        if not title:
            raise PermanentImportError(f"Steam record {appid_str} missing name")

        release_date, release_year = _parse_steam_date(raw.get("release_date"))

        metacritic = raw.get("metacritic")
        metacritic_score = metacritic.get("score") if isinstance(metacritic, dict) else None
        review_rating = raw.get("review_rating")
        rating: float | None = None
        if isinstance(metacritic_score, (int, float)) and metacritic_score > 0:
            rating = round(min(10.0, float(metacritic_score) / 10.0), 1)
        elif isinstance(review_rating, (int, float)) and review_rating > 0:
            rating = round(min(10.0, float(review_rating)), 1)

        screenshots: list[str] = []
        for shot in raw.get("screenshots") or []:
            if isinstance(shot, dict):
                url = shot.get("path_full") or shot.get("path_thumbnail")
                if isinstance(url, str) and url.strip():
                    screenshots.append(url.strip())
            elif isinstance(shot, str) and shot.strip():
                screenshots.append(shot.strip())

        image_url = raw.get("header_image")
        if not isinstance(image_url, str) or not image_url.strip():
            image_url = f"https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/{appid_str}/header.jpg"
        else:
            image_url = image_url.strip()

        backdrop_url = raw.get("background")
        if isinstance(backdrop_url, str):
            backdrop_url = backdrop_url.strip() or None
        else:
            backdrop_url = None

        app_type = str(raw.get("type") or "game").strip().lower()
        is_dlc = app_type in _EXCLUDED_APP_TYPES or bool(_DLC_TITLE_RE.search(title))

        raw_platforms = raw.get("platforms")
        platforms = tuple(raw_platforms) if isinstance(raw_platforms, (list, tuple)) else (PC_PLATFORM_SLUG,)

        return NormalizedItem(
            external_source=self.source,
            external_id=appid_str,
            category=CategoryCode.GAME,
            title_ru=title[:500],
            title_original=title[:500],
            title_en=title[:500],
            description=_clean_text(raw.get("short_description")),
            release_date=release_date,
            release_year=release_year,
            image_url=image_url,
            rating=rating,
            backdrop_url=backdrop_url,
            screenshots=tuple(screenshots[:8]),
            source_format="pc_game",
            platforms=platforms,
            is_dlc=is_dlc,
        )

"""AI recommendation engine powered by the shared AI client and user library ratings."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
import json
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.database.models import Category, CategoryCode, LibraryEntry, LibraryStatus, MediaItem, _normalize_search_text
from app.importers.mangadex import MangaDexAdapter
from app.importers.steam import SteamAdapter
from app.importers.tmdb import TmdbAdapter
from app.schemas.recommendations import (
    RecommendationItem,
    RecommendationProfileItem,
    RecommendationProfileResponse,
    RecommendationRequest,
    RecommendationResponse,
    RecommendationTargetType,
)
from app.services import ai_client
from app.services.media import _parse_screenshots

TARGET_DESCRIPTIONS_RU: dict[RecommendationTargetType, str] = {
    "game": "компьютерные игры (PC / Steam)",
    "movie": "художественные полнометражные фильмы",
    "series": "телесериалы (игровые сериалы, не аниме)",
    "anime": "японское аниме (аниме-сериалы или полнометражные аниме)",
    "animation": "мультфильмы и анимационные проекты (западная, мировая или полнометражная анимация)",
    "manga": "мангу, манхву, маньхуа или комиксы",
}


def target_to_category_code(target_type: RecommendationTargetType) -> CategoryCode:
    if target_type == "game":
        return CategoryCode.GAME
    if target_type == "movie":
        return CategoryCode.MOVIE
    if target_type == "series":
        return CategoryCode.SERIES
    if target_type == "manga":
        return CategoryCode.MANGA
    return CategoryCode.ANIMATION


def resolve_ai_config_tuple(
    db: Session | None = None,
) -> tuple[str | None, str, str, str | None]:
    """Return (api_key, base_url, model, proxy_url) from centralized AI configuration."""
    cfg = ai_client.resolve_ai_config(db)
    return cfg.api_key, cfg.base_url, cfg.model, cfg.proxy_url


def _collect_library_context(db: Session) -> tuple[
    list[RecommendationProfileItem],
    list[MediaItem],
    list[MediaItem],
    set[str],
    set[tuple[str, str]],
    list[MediaItem],
]:
    """Collect rated items, favorite wishlist items, rejected items, and exclusion sets."""
    all_items = list(
        db.scalars(
            select(MediaItem).options(
                selectinload(MediaItem.category),
                selectinload(MediaItem.library),
            )
        )
    )

    rated_items: list[RecommendationProfileItem] = []
    fav_wishlist: list[MediaItem] = []
    rejected_items: list[MediaItem] = []
    excluded_norm_titles: set[str] = set()
    excluded_ext_ids: set[tuple[str, str]] = set()
    unmarked_items: list[MediaItem] = []

    for it in all_items:
        lib = it.library
        status = lib.status if lib else None
        if status is None:
            unmarked_items.append(it)
            continue

        # Any item with a status (watched, played, want_to_watch, want_to_play, not_wanted)
        # must NEVER be recommended.
        for t in (it.title_ru, it.title_original, it.title_en):
            if t:
                nt = _normalize_search_text(t)
                if nt:
                    excluded_norm_titles.add(nt)
        if it.alt_titles:
            for alt in it.alt_titles.split(" | "):
                nt = _normalize_search_text(alt)
                if nt:
                    excluded_norm_titles.add(nt)
        if it.external_source and it.external_id:
            excluded_ext_ids.add((it.external_source, it.external_id))

        if status in (
            LibraryStatus.WATCHED.value,
            LibraryStatus.PLAYED.value,
            LibraryStatus.READ.value,
        ):
            rating_val = lib.user_rating if (lib and lib.user_rating is not None) else 5
            rated_items.append(
                RecommendationProfileItem(
                    media_id=it.id,
                    category=it.category.code,
                    title_ru=it.title_ru,
                    title_original=it.title_original,
                    release_year=it.release_year,
                    status=status,
                    user_rating=int(rating_val),
                    is_favorite=bool(lib.is_favorite) if lib else False,
                    personal_note=lib.personal_note if lib else None,
                )
            )
        elif status in (
            LibraryStatus.WANT_TO_WATCH.value,
            LibraryStatus.WANT_TO_PLAY.value,
            LibraryStatus.WANT_TO_READ.value,
        ):
            if lib and lib.is_favorite:
                fav_wishlist.append(it)
        elif status == LibraryStatus.NOT_WANTED.value:
            rejected_items.append(it)

    rated_items.sort(
        key=lambda x: (x.user_rating, 1 if x.is_favorite else 0, x.media_id),
        reverse=True,
    )
    return (
        rated_items,
        fav_wishlist,
        rejected_items,
        excluded_norm_titles,
        excluded_ext_ids,
        unmarked_items,
    )


def _query_marked_titles_for_category(
    db: Session, target_type: RecommendationTargetType
) -> list[str]:
    """Return marked titles in the target category, prioritizing completed/rejected items first."""
    target_cat = target_to_category_code(target_type)
    rows = db.execute(
        select(MediaItem.title_ru, LibraryEntry.status)
        .join(MediaItem.category)
        .join(MediaItem.library)
        .where(
            LibraryEntry.status.is_not(None),
            Category.code == target_cat.value,
        )
    ).all()
    high_priority = {
        LibraryStatus.PLAYED.value,
        LibraryStatus.WATCHED.value,
        LibraryStatus.READ.value,
        LibraryStatus.NOT_WANTED.value,
    }
    first: list[str] = []
    rest: list[str] = []
    for title_ru, status in rows:
        if status in high_priority:
            first.append(title_ru)
        else:
            rest.append(title_ru)
    return [*first, *rest]


def _select_representative_rated_items(
    rated_items: list[RecommendationProfileItem], max_items: int = 80
) -> list[RecommendationProfileItem]:
    """Keep both highest-rated loves and lowest-rated dislikes within token budget."""
    if len(rated_items) <= max_items:
        return rated_items
    top_count = int(max_items * 0.7)
    bottom_count = max_items - top_count
    return [*rated_items[:top_count], *rated_items[-bottom_count:]]


def _build_taste_profile_payload(
    rated_items: list[RecommendationProfileItem],
    fav_wishlist: list[MediaItem],
    rejected_items: list[MediaItem],
) -> dict[str, Any]:
    """Build a compact JSON-serializable taste profile from the user's library ratings."""
    selected = _select_representative_rated_items(rated_items, max_items=80)
    rated_json: list[dict[str, Any]] = []
    for r in selected:
        entry: dict[str, Any] = {
            "title": r.title_ru,
            "category": r.category,
            "rating": r.user_rating,
        }
        if r.title_original and r.title_original != r.title_ru:
            entry["original_title"] = r.title_original
        if r.release_year:
            entry["year"] = r.release_year
        if r.is_favorite:
            entry["favorite"] = True
        if r.personal_note and r.personal_note.strip():
            entry["note"] = r.personal_note.strip()[:120]
        rated_json.append(entry)

    payload: dict[str, Any] = {"rated_titles": rated_json}
    if fav_wishlist:
        payload["favorite_wishlist"] = [it.title_ru for it in fav_wishlist[:20]]
    if rejected_items:
        payload["not_interested"] = [it.title_ru for it in rejected_items[:30]]
    return payload


def build_recommendation_prompt(
    *,
    target_type: RecommendationTargetType,
    count: int,
    all_marked_titles: list[str],
    exclude_titles: list[str],
    rated_items: list[RecommendationProfileItem] | None = None,
    fav_wishlist: list[MediaItem] | None = None,
    rejected_items: list[MediaItem] | None = None,
    custom_wish: str | None = None,
) -> str:
    target_desc = TARGET_DESCRIPTIONS_RU[target_type]
    request_candidates = max(count + 6, 16)
    cand_hits = (request_candidates + 1) // 2
    cand_unexpected = request_candidates // 2
    final_hits = (count + 1) // 2
    final_unexpected = count // 2

    rated_list = rated_items or []
    wishlist_list = fav_wishlist or []
    rejected_list = rejected_items or []

    lines: list[str] = [
        "# Персональный ИИ-рекомендатель MediaVault",
        "",
        "Ты — умный персональный рекомендатель игр, фильмов, сериалов, аниме, мультфильмов и манги/комиксов.",
        f"Целевая категория для этой подборки: **{target_desc}**.",
        "",
        "## 1. Профиль вкусов пользователя (данные из библиотеки в JSON)",
    ]

    if rated_list or wishlist_list or rejected_list:
        taste_payload = _build_taste_profile_payload(rated_list, wishlist_list, rejected_list)
        taste_json = json.dumps(taste_payload, ensure_ascii=False, indent=2)
        lines.extend(
            [
                "Проанализируй оценки пользователя по шкале 0–10 (`rating`), отметки избранного (`favorite: true`), личные заметки (`note`), приоритетный вишлист (`favorite_wishlist`) и отклонённые тайтлы (`not_interested`):",
                "- Оценки 8–10 и `favorite: true` — сильный сигнал любимых жанров, атмосферы, тем и авторской подачи.",
                "- Оценки 5–7 — нейтральное или умеренно положительное отношение.",
                "- Оценки 0–4 и список `not_interested` — антипатии, которых стоит избегать.",
                "```json",
                taste_json,
                "```",
            ]
        )
    else:
        lines.append(
            "В библиотеке пользователя пока нет оценённых произведений. Опирайся на текущее пожелание (если указано), а также подбери сильные признанные работы и интересные неочевидные находки в целевой категории."
        )

    lines.extend(
        [
            "",
            "## 2. Баланс подборки 50/50",
            f"Для итоговой подборки из {count} позиций нужен баланс **{final_hits} надёжных попаданий + {final_unexpected} неожиданных открытий**.",
            f"Поэтому предложи **{request_candidates}** вариантов с запасом: ровно **{cand_hits}** с `\"kind\": \"hit\"` и ровно **{cand_unexpected}** с `\"kind\": \"unexpected\"`:",
            f"- `\"kind\": \"hit\"` ({cand_hits} шт.) — **надёжные попадания**, максимально близкие к высоко оценённым тайтлам пользователя (и к текущему пожеланию, если оно указано).",
            f"- `\"kind\": \"unexpected\"` ({cand_unexpected} шт.) — **неожиданные открытия**: нестандартные, скрытые жемчужины, смежные жанры или свежая подача, которые всё равно способны приятно удивить пользователя.",
            "",
            "## 3. Правила рекомендаций",
            "- Не предлагай ничего из списка исключений, а также другие сезоны, ремейки или прямые продолжения уже отмеченных произведений.",
            "- Предлагай только реально существующие произведения; не выдумывай названия, годы выхода или рейтинги.",
            "- Кратко и без спойлеров объясняй, почему произведение может понравиться (ссылаясь на конкретные высоко оценённые тайтлы из профиля пользователя, если они есть).",
            "- Если у рекомендации есть спорные моменты или риски (например, медленный старт, незавершённость, специфический юмор) — честно укажи это в поле `risks`.",
        ]
    )

    if custom_wish and custom_wish.strip():
        lines.extend(
            [
                "",
                "## 4. Текущее пожелание пользователя к этой подборке (ОБЯЗАТЕЛЬНО УЧЕСТЬ):",
                custom_wish.strip(),
                "Учти это пожелание во всей подборке: варианты `\"hit\"` должны стать точным попаданием под запрос и оценки пользователя, а варианты `\"unexpected\"` — неожиданными, небанальными находками в рамках этого же пожелания.",
            ]
        )

    do_not_suggest = list(dict.fromkeys([*exclude_titles, *all_marked_titles]))
    if do_not_suggest:
        lines.extend(
            [
                "",
                "## 5. СТРОГО ИСКЛЮЧИТЬ (уже просмотрено/сыграно/прочитано, в планах, отклонено или уже предлагалось):",
                ", ".join(do_not_suggest[:450]),
            ]
        )

    lines.extend(
        [
            "",
            "## 6. Формат ответа",
            f"1. Предложи ровно {request_candidates} реальных произведений в категории **{target_desc}** ({cand_hits} `\"hit\"` и {cand_unexpected} `\"unexpected\"`).",
            "2. Не превращай описания в длинные пересказы сюжета — важно кратко передать суть без спойлеров.",
            "3. Верни ответ СТРОГО в формате валидного JSON-массива объектов (без пояснений и markdown-обёрток вокруг JSON):",
            "[",
            "  {",
            '    "title_ru": "Русское название",',
            '    "title_original": "Оригинальное / английское название",',
            '    "release_year": 2023,',
            '    "kind": "hit",',
            '    "genres": "Жанры через запятую",',
            '    "summary": "Краткое описание завязки без спойлеров (1–2 предложения).",',
            '    "reason": "Почему может понравиться пользователю с учётом его оценок/пожелания (1–2 предложения).",',
            '    "risks": "Возможные причины, почему может не понравиться (или null, если явных рисков нет).",',
            '    "completion_status": "Завершён / Онгоинг / Самостоятельное произведение (если применимо, иначе null)",',
            '    "audience_rating": "Кратко рейтинг аудитории, например IMDb 8.4 или Steam 94% (если доступен, иначе null)"',
            "  }",
            "]",
        ]
    )
    return "\n".join(lines)


def get_recommendation_profile(db: Session) -> RecommendationProfileResponse:
    api_key, base_url, model, _proxy = resolve_ai_config_tuple(db)
    rated_items, fav_wishlist, rejected_items, _excluded_norm, _, _ = _collect_library_context(db)

    all_marked_count = len(
        db.scalars(
            select(LibraryEntry.media_id).where(LibraryEntry.status.is_not(None))
        ).all()
    )
    game_marked_titles = _query_marked_titles_for_category(db, "game")

    avg_rating: float | None = None
    if rated_items:
        avg_rating = round(sum(r.user_rating for r in rated_items) / len(rated_items), 2)

    prompt_preview = build_recommendation_prompt(
        target_type="game",
        count=10,
        all_marked_titles=game_marked_titles,
        exclude_titles=[],
        rated_items=rated_items,
        fav_wishlist=fav_wishlist,
        rejected_items=rejected_items,
    )

    return RecommendationProfileResponse(
        model=model,
        provider_url=base_url,
        configured=bool(api_key),
        rated_count=len(rated_items),
        excluded_count=all_marked_count,
        average_rating=avg_rating,
        rated_items=rated_items,
        prompt_preview=prompt_preview,
    )


_active_db: ContextVar[Session | None] = ContextVar("_active_db", default=None)


def _extract_json_array(raw_text: str) -> list[dict[str, Any]]:
    return ai_client.extract_json_payload(raw_text, expect="array")


def _call_llm(
    prompt: str,
    db: Session | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    effective_db = db if db is not None else _active_db.get()
    return ai_client.call_ai_json(
        prompt,
        system_prompt=(
            "Ты — персональный ИИ-рекомендатель развлечений. "
            "Отвечай строго валидным JSON-массивом объектов без markdown-обёрток и лишнего текста."
        ),
        db=effective_db,
        temperature=0.7,
        expect="array",
        read_timeout=45.0,
    )


def _clean_optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.casefold() in ("null", "none", "n/a", "нет", "-"):
        return None
    return text


def _parse_recommendation_kind(value: Any) -> Literal["hit", "unexpected"] | None:
    if value is None:
        return None
    raw = str(value).strip().lower()
    if raw in ("hit", "unexpected"):
        return raw  # type: ignore[return-value]
    return None


def _select_balanced_recommendations(
    items: list[RecommendationItem], count: int
) -> list[RecommendationItem]:
    """Select half reliable hits and half unexpected discoveries, backfilling if needed."""
    if len(items) <= count and not any(it.recommendation_kind == "unexpected" for it in items):
        return items[:count]

    hit_quota = (count + 1) // 2
    unexpected_quota = count // 2

    hits = [it for it in items if it.recommendation_kind != "unexpected"]
    unexpected = [it for it in items if it.recommendation_kind == "unexpected"]

    chosen_hits = hits[:hit_quota]
    chosen_unexpected = unexpected[:unexpected_quota]

    remaining = count - (len(chosen_hits) + len(chosen_unexpected))
    if remaining > 0:
        for extra in [*hits[hit_quota:], *unexpected[unexpected_quota:]]:
            if extra.recommendation_kind == "unexpected":
                chosen_unexpected.append(extra)
            else:
                chosen_hits.append(extra)
            remaining -= 1
            if remaining <= 0:
                break

    return [*chosen_hits, *chosen_unexpected][:count]


def _build_item_from_normalized(
    f: Any, category: CategoryCode, c: dict[str, Any]
) -> RecommendationItem:
    return RecommendationItem(
        title_ru=f.title_ru,
        title_original=f.title_original or c["title_original"],
        title_en=f.title_en,
        category=category,
        release_date=f.release_date,
        release_year=f.release_year or c["release_year"],
        description=f.description or c["summary"],
        reason=c["reason"],
        recommendation_kind=c["kind"],
        genres=c["genres"],
        risks=c["risks"],
        completion_info=c["completion_info"],
        audience_rating_text=c["audience_rating_text"],
        image_url=str(f.image_url) if f.image_url else None,
        rating=f.rating,
        logo_url=str(f.logo_url) if f.logo_url else None,
        backdrop_url=str(f.backdrop_url) if f.backdrop_url else None,
        screenshots=[str(u) for u in f.screenshots],
        source_format=f.source_format,
        publication_status=f.publication_status,
        external_source=f.external_source,
        external_id=f.external_id,
    )


def generate_recommendations(
    db: Session, payload: RecommendationRequest
) -> RecommendationResponse:
    (
        rated_items,
        fav_wishlist,
        rejected_items,
        excluded_norm_titles,
        excluded_ext_ids,
        unmarked_items,
    ) = _collect_library_context(db)

    for ex in payload.exclude_titles:
        nt = _normalize_search_text(ex)
        if nt:
            excluded_norm_titles.add(nt)

    target_cat = target_to_category_code(payload.target_type)
    marked_titles = _query_marked_titles_for_category(db, payload.target_type)

    prompt = build_recommendation_prompt(
        target_type=payload.target_type,
        count=payload.count,
        all_marked_titles=marked_titles,
        exclude_titles=payload.exclude_titles,
        rated_items=rated_items,
        fav_wishlist=fav_wishlist,
        rejected_items=rejected_items,
        custom_wish=payload.custom_wish,
    )

    token = _active_db.set(db)
    try:
        model_used, raw_candidates = _call_llm(prompt)
    finally:
        _active_db.reset(token)

    # Index unmarked DB items by normalized title for instant local enrichment
    unmarked_by_norm: dict[str, MediaItem] = {}
    for it in unmarked_items:
        if it.category.code != target_cat.value:
            continue
        for t in (it.title_ru, it.title_original, it.title_en):
            if t:
                nt = _normalize_search_text(t)
                if nt and nt not in unmarked_by_norm:
                    unmarked_by_norm[nt] = it

    hit_candidates: list[dict[str, Any]] = []
    unexpected_candidates: list[dict[str, Any]] = []
    seen_batch_norms: set[str] = set()
    per_bucket_cap = payload.count + 3

    for cand in raw_candidates:
        t_ru = str(cand.get("title_ru") or "").strip()
        t_orig = str(cand.get("title_original") or "").strip() or None
        if not t_ru and t_orig:
            t_ru = t_orig
        if not t_ru:
            continue

        norm_ru = _normalize_search_text(t_ru)
        norm_orig = _normalize_search_text(t_orig) if t_orig else ""

        if not norm_ru or norm_ru in excluded_norm_titles or (norm_orig and norm_orig in excluded_norm_titles):
            continue
        if norm_ru in seen_batch_norms or (norm_orig and norm_orig in seen_batch_norms):
            continue

        seen_batch_norms.add(norm_ru)
        if norm_orig:
            seen_batch_norms.add(norm_orig)

        rec_kind = _parse_recommendation_kind(cand.get("kind"))
        entry = {
            "title_ru": t_ru,
            "title_original": t_orig,
            "release_year": cand.get("release_year") if isinstance(cand.get("release_year"), int) else None,
            "kind": rec_kind,
            "genres": _clean_optional_text(cand.get("genres")),
            "summary": _clean_optional_text(cand.get("summary")),
            "reason": str(cand.get("reason") or "Подходит под ваши вкусы и текущее пожелание.").strip(),
            "risks": _clean_optional_text(cand.get("risks")),
            "completion_info": _clean_optional_text(cand.get("completion_status")),
            "audience_rating_text": _clean_optional_text(cand.get("audience_rating")),
            "norm_ru": norm_ru,
            "norm_orig": norm_orig,
        }
        if rec_kind == "unexpected":
            if len(unexpected_candidates) < per_bucket_cap:
                unexpected_candidates.append(entry)
        else:
            if len(hit_candidates) < per_bucket_cap:
                hit_candidates.append(entry)

    hit_quota = (payload.count + 1) // 2
    unexpected_quota = payload.count // 2
    if unexpected_candidates:
        filtered_candidates = [
            *hit_candidates[: hit_quota + 3],
            *unexpected_candidates[: unexpected_quota + 3],
            *hit_candidates[hit_quota + 3 :],
            *unexpected_candidates[unexpected_quota + 3 :],
        ][: max(payload.count + 6, 16)]
    else:
        filtered_candidates = hit_candidates[: payload.count + 3]

    steam = SteamAdapter() if payload.target_type == "game" else None
    mangadex = MangaDexAdapter() if payload.target_type == "manga" else None
    tmdb = TmdbAdapter.from_env() if payload.target_type not in ("game", "manga") else None

    def enrich_one(c: dict[str, Any]) -> RecommendationItem | None:
        # 1. Check unmarked local DB items first
        local_hit = unmarked_by_norm.get(c["norm_ru"]) or (
            unmarked_by_norm.get(c["norm_orig"]) if c["norm_orig"] else None
        )
        if local_hit is not None:
            return RecommendationItem(
                title_ru=local_hit.title_ru,
                title_original=local_hit.title_original or c["title_original"],
                title_en=local_hit.title_en,
                category=CategoryCode(local_hit.category.code),
                release_date=local_hit.release_date,
                release_year=local_hit.release_year or c["release_year"],
                description=local_hit.description or c["summary"],
                reason=c["reason"],
                recommendation_kind=c["kind"],
                genres=c["genres"],
                risks=c["risks"],
                completion_info=c["completion_info"],
                audience_rating_text=c["audience_rating_text"],
                image_url=local_hit.image_url,
                rating=local_hit.rating,
                logo_url=local_hit.logo_url,
                backdrop_url=local_hit.backdrop_url,
                screenshots=_parse_screenshots(local_hit.screenshots_json),
                source_format=local_hit.source_format,
                publication_status=local_hit.publication_status,
                external_source=local_hit.external_source,
                external_id=local_hit.external_id,
                existing_media_id=local_hit.id,
                existing_status=None,
                existing_user_rating=None,
                existing_is_favorite=bool(local_hit.library.is_favorite) if local_hit.library else False,
            )

        # 2. Search external catalog (Steam, MangaDex, or TMDB) for poster/metadata
        queries = [q for q in (c["title_original"], c["title_ru"]) if q]
        if payload.target_type == "game" and steam is not None:
            for q in queries[:1]:
                try:
                    found = steam.search_external(q, limit=1)
                except Exception:
                    found = []
                for f in found:
                    if (f.external_source, f.external_id) in excluded_ext_ids:
                        return None
                    if _normalize_search_text(f.title_ru) in excluded_norm_titles:
                        return None
                    return _build_item_from_normalized(f, CategoryCode.GAME, c)
        elif payload.target_type == "manga" and mangadex is not None:
            for q in queries[:1]:
                try:
                    found = mangadex.search_external(q, limit=2)
                except Exception:
                    found = []
                for f in found:
                    if (f.external_source, f.external_id) in excluded_ext_ids:
                        return None
                    if _normalize_search_text(f.title_ru) in excluded_norm_titles:
                        return None
                    return _build_item_from_normalized(f, CategoryCode.MANGA, c)
        elif tmdb is not None:
            for q in queries:
                try:
                    found = tmdb.search_external(q, limit=4)
                except Exception:
                    found = []
                for f in found:
                    eff_cat = f.effective_category()
                    if eff_cat != target_cat:
                        continue
                    if (f.external_source, f.external_id) in excluded_ext_ids:
                        return None
                    if _normalize_search_text(f.title_ru) in excluded_norm_titles:
                        return None
                    return _build_item_from_normalized(f, eff_cat, c)

        # Fallback: return LLM item directly so user can still add it in 1 click
        return RecommendationItem(
            title_ru=c["title_ru"],
            title_original=c["title_original"],
            title_en=c["title_original"],
            category=target_cat,
            release_year=c["release_year"],
            description=c["summary"],
            reason=c["reason"],
            recommendation_kind=c["kind"],
            genres=c["genres"],
            risks=c["risks"],
            completion_info=c["completion_info"],
            audience_rating_text=c["audience_rating_text"],
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        enriched_list = list(pool.map(enrich_one, filtered_candidates))

    valid_items: list[RecommendationItem] = []
    seen_ext: set[tuple[str | None, str | None, str]] = set()
    for item in enriched_list:
        if item is None:
            continue
        # Check if this enriched external_id already exists in unmarked DB items
        if item.existing_media_id is None and item.external_source and item.external_id:
            existing_db = db.scalar(
                select(MediaItem)
                .options(selectinload(MediaItem.library))
                .where(
                    MediaItem.external_source == item.external_source,
                    MediaItem.external_id == item.external_id,
                )
            )
            if existing_db is not None:
                if existing_db.library and existing_db.library.status is not None:
                    continue
                item.existing_media_id = existing_db.id
                item.existing_is_favorite = (
                    bool(existing_db.library.is_favorite) if existing_db.library else False
                )

        dedup_k = (item.external_source, item.external_id, _normalize_search_text(item.title_ru))
        if dedup_k in seen_ext:
            continue
        seen_ext.add(dedup_k)
        valid_items.append(item)

    final_items = _select_balanced_recommendations(valid_items, payload.count)

    return RecommendationResponse(
        target_type=payload.target_type,
        model=model_used,
        rated_count=len(rated_items),
        excluded_count=len(marked_titles),
        prompt_used=prompt,
        items=final_items,
    )

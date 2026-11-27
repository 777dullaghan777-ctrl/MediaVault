"""Import endpoints: adapter health, persistent job lifecycle, sync cursors and history."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import REPO_DIR
from app.database.models import Category, LibraryEntry, MediaItem
from app.database.session import SessionLocal, get_db
from app.importers.anilist import AniListAdapter
from app.importers.base import (
    AdapterHealthStatus,
    AdapterNotConfiguredError,
    PermanentImportError,
    TransientImportError,
)
from app.importers.mangadex import MangaDexAdapter
from app.importers.steam import SteamAdapter
from app.importers.tmdb import TmdbAdapter
from app.schemas.imports import (
    AdapterInfoRead,
    ExternalImportItemRequest,
    ExternalSearchResponse,
    ExternalSearchResultItem,
    ImportJobCreate,
    ImportJobListResponse,
    ImportJobRead,
    ImportRunRequest,
    ImportSyncRequest,
    MangaDexBackfillResponse,
    SyncCursorRead,
    SyncHistoryRead,
    TmdbKeyUpdateRequest,
)
from app.schemas.media import MediaItemCreate, MediaItemRead
from app.services import media as media_service
from app.services.import_service import (
    DbImportSink,
    ImportService,
    InvalidImportStateError,
    UnknownImportJobError,
    UnknownImportSourceError,
    import_job_to_read,
)

ENV_FILE_PATH = REPO_DIR / ".env"

router = APIRouter(prefix="/imports", tags=["imports"])

service = ImportService(session_factory=SessionLocal)
service.register_adapter(SteamAdapter())
service.register_adapter(TmdbAdapter.from_env())
service.register_adapter(MangaDexAdapter())


def get_import_service() -> ImportService:
    """FastAPI dependency; tests override it to inject a service with fakes."""
    return service


@router.get("/adapters", response_model=list[AdapterInfoRead])
def list_import_adapters(
    svc: ImportService = Depends(get_import_service),
) -> list[AdapterInfoRead]:
    return [
        AdapterInfoRead(source=health.source, status=health.status, detail=health.detail)
        for health in svc.adapter_health()
    ]


def _write_env_var(env_var: str, value: str) -> None:
    if ENV_FILE_PATH.is_file():
        lines = ENV_FILE_PATH.read_text(encoding="utf-8").splitlines()
    else:
        example_path = REPO_DIR / ".env.example"
        lines = (
            example_path.read_text(encoding="utf-8").splitlines()
            if example_path.is_file()
            else []
        )

    other_var = (
        "MEDIAVAULT_TMDB_API_KEY"
        if env_var == "MEDIAVAULT_TMDB_ACCESS_TOKEN"
        else "MEDIAVAULT_TMDB_ACCESS_TOKEN"
    )
    updated: list[str] = []
    replaced = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(f"{env_var}=") or stripped.startswith(f"# {env_var}="):
            updated.append(f"{env_var}={value}")
            replaced = True
        elif stripped.startswith(f"{other_var}="):
            updated.append(f"{other_var}=")
        else:
            updated.append(line)

    if not replaced:
        updated.append(f"{env_var}={value}")

    ENV_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    ENV_FILE_PATH.write_text("\n".join(updated) + "\n", encoding="utf-8")


@router.post("/tmdb-key", response_model=AdapterInfoRead)
def save_tmdb_key(
    payload: TmdbKeyUpdateRequest,
    svc: ImportService = Depends(get_import_service),
) -> AdapterInfoRead:
    raw_key = payload.key.strip()
    if raw_key.lower().startswith("bearer "):
        raw_key = raw_key[7:].strip()
    if len(raw_key) < 8:
        raise HTTPException(status_code=422, detail="Ключ TMDB слишком короткий")

    is_jwt = raw_key.startswith("eyJ") or len(raw_key) > 60
    env_var = "MEDIAVAULT_TMDB_ACCESS_TOKEN" if is_jwt else "MEDIAVAULT_TMDB_API_KEY"
    _write_env_var(env_var, raw_key)

    adapter = (
        TmdbAdapter(access_token=raw_key)
        if is_jwt
        else TmdbAdapter(api_key=raw_key)
    )
    svc.register_adapter(adapter)
    health = adapter.health()
    return AdapterInfoRead(source=health.source, status=health.status, detail=health.detail)


@router.get("/cursors", response_model=list[SyncCursorRead])
def list_sync_cursors(
    svc: ImportService = Depends(get_import_service),
) -> list[SyncCursorRead]:
    return svc.list_cursors()


@router.get("/history", response_model=list[SyncHistoryRead])
def list_sync_history(
    svc: ImportService = Depends(get_import_service),
) -> list[SyncHistoryRead]:
    return svc.list_history()


def backfill_mangadex_publication_statuses(
    db: Session, adapter: MangaDexAdapter
) -> tuple[int, int]:
    """Populate missing ``publication_status`` on existing MangaDex items."""
    missing_rows = list(
        db.scalars(
            select(MediaItem).where(
                MediaItem.external_source == "mangadex",
                MediaItem.external_id.is_not(None),
                MediaItem.publication_status.is_(None),
            )
        )
    )
    if not missing_rows:
        return 0, 0

    ids = [row.external_id for row in missing_rows if row.external_id]
    status_map = adapter.fetch_statuses_by_ids(ids)
    updated = 0
    now = datetime.utcnow()
    for row in missing_rows:
        ext_id = (row.external_id or "").strip().lower()
        pub_status = status_map.get(ext_id)
        if pub_status:
            row.publication_status = pub_status
            row.updated_at = now
            updated += 1
    if updated:
        db.commit()
    remaining = len(missing_rows) - updated
    return updated, remaining


@router.post("/mangadex-backfill-status", response_model=MangaDexBackfillResponse)
def backfill_mangadex_statuses_endpoint(
    db: Session = Depends(get_db),
    svc: ImportService = Depends(get_import_service),
) -> MangaDexBackfillResponse:
    try:
        adapter = svc.get_adapter("mangadex")
    except UnknownImportSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not isinstance(adapter, MangaDexAdapter):
        raise HTTPException(status_code=422, detail="MangaDex adapter is not active")

    try:
        updated, remaining = backfill_mangadex_publication_statuses(db, adapter)
    except TransientImportError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PermanentImportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return MangaDexBackfillResponse(updated=updated, remaining_without_status=remaining)


@router.post("/sync", response_model=ImportJobRead)
def sync_source(
    payload: ImportSyncRequest,
    db: Session = Depends(get_db),
    svc: ImportService = Depends(get_import_service),
) -> ImportJobRead:
    try:
        health = svc.health_for(payload.source)
    except UnknownImportSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if health.status != AdapterHealthStatus.AVAILABLE:
        raise HTTPException(
            status_code=501,
            detail=(
                f"Адаптер '{payload.source}' не настроен или недоступен "
                f"(status: {health.status.value}). {health.detail or ''}"
            ).strip(),
        )

    job = svc.create_incremental_sync_job(
        payload.source,
        category=payload.category,
        page_size=payload.page_size,
        max_items=payload.max_items,
        max_pages=payload.max_pages,
    )
    job = svc.run(job.id, sink=DbImportSink(db))
    if payload.source == "mangadex":
        adapter = svc.get_adapter("mangadex")
        if isinstance(adapter, MangaDexAdapter):
            try:
                backfill_mangadex_publication_statuses(db, adapter)
            except (TransientImportError, PermanentImportError):
                pass
    return import_job_to_read(job)


@router.post("", response_model=ImportJobRead, status_code=201)
def create_import_job(
    payload: ImportJobCreate, svc: ImportService = Depends(get_import_service)
) -> ImportJobRead:
    try:
        job = svc.create_job(
            source=payload.source,
            scope=payload.scope,
            category=payload.category,
            page_size=payload.page_size,
            max_items=payload.max_items,
            max_pages=payload.max_pages,
        )
    except UnknownImportSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return import_job_to_read(job)


@router.get("/search", response_model=ExternalSearchResponse)
def search_external_catalog(
    source: Annotated[str, Query(min_length=1, max_length=32, description="Источник (steam, tmdb, mangadex, anilist)")],
    q: Annotated[str, Query(min_length=1, max_length=200, description="Поисковый запрос, ID или ссылка")],
    limit: Annotated[int, Query(ge=1, le=20)] = 10,
    db: Session = Depends(get_db),
    svc: ImportService = Depends(get_import_service),
) -> ExternalSearchResponse:
    try:
        adapter = svc.get_adapter(source)
        health = adapter.health()
    except UnknownImportSourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if health.status != AdapterHealthStatus.AVAILABLE:
        raise HTTPException(
            status_code=501,
            detail=(
                f"Адаптер '{source}' не настроен или недоступен "
                f"(status: {health.status.value}). {health.detail or ''}"
            ).strip(),
        )

    try:
        normalized_items = adapter.search_external(q, limit=limit)
    except AdapterNotConfiguredError as exc:
        raise HTTPException(status_code=501, detail=str(exc)) from exc
    except TransientImportError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except PermanentImportError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    ext_ids = list({item.external_id for item in normalized_items})
    existing_map: dict[tuple[str, str], tuple[int, str | None, int | None, bool]] = {}
    if ext_ids:
        existing_rows = db.execute(
            select(
                Category.code,
                MediaItem.external_id,
                MediaItem.id,
                LibraryEntry.status,
                LibraryEntry.user_rating,
                LibraryEntry.is_favorite,
            )
            .join(MediaItem.category)
            .outerjoin(MediaItem.library)
            .where(
                MediaItem.external_source == source,
                MediaItem.external_id.in_(ext_ids),
            )
        ).all()
        for cat_code, ext_id, media_id, lib_status, lib_rating, lib_fav in existing_rows:
            if ext_id is not None:
                existing_map[(str(cat_code), str(ext_id))] = (
                    int(media_id),
                    str(lib_status) if lib_status is not None else None,
                    int(lib_rating) if lib_rating is not None else None,
                    bool(lib_fav) if lib_fav is not None else False,
                )

    results: list[ExternalSearchResultItem] = []
    for item in normalized_items:
        effective_cat = item.effective_category()
        existing_info = existing_map.get((effective_cat.value, item.external_id))
        results.append(
            ExternalSearchResultItem(
                external_source=item.external_source,
                external_id=item.external_id,
                category=effective_cat,
                title_ru=item.title_ru,
                title_original=item.title_original,
                title_en=item.title_en,
                alt_titles=item.alt_titles,
                description=item.description,
                release_date=item.release_date,
                release_year=item.release_year,
                image_url=str(item.image_url) if item.image_url else None,
                rating=item.rating,
                logo_url=str(item.logo_url) if item.logo_url else None,
                backdrop_url=str(item.backdrop_url) if item.backdrop_url else None,
                screenshots=[str(u) for u in item.screenshots],
                source_format=item.source_format,
                publication_status=item.publication_status,
                existing_media_id=existing_info[0] if existing_info else None,
                existing_status=existing_info[1] if existing_info else None,
                existing_user_rating=existing_info[2] if existing_info else None,
                existing_is_favorite=existing_info[3] if existing_info else False,
            )
        )
    return ExternalSearchResponse(source=source, query=q.strip(), items=results)


@router.post("/add-item", response_model=MediaItemRead)
def add_external_item(
    payload: ExternalImportItemRequest,
    db: Session = Depends(get_db),
) -> MediaItemRead:
    alt_titles = payload.alt_titles
    if not alt_titles and payload.external_source == "tmdb":
        try:
            adapter = service.get_adapter("tmdb")
            if hasattr(adapter, "fetch_alt_titles"):
                alt_titles = adapter.fetch_alt_titles(payload.external_id)
        except Exception:
            alt_titles = None

    create_payload = MediaItemCreate(
        category=payload.category,
        title_ru=payload.title_ru,
        title_original=payload.title_original,
        title_en=payload.title_en,
        alt_titles=alt_titles,
        description=payload.description,
        release_date=payload.release_date,
        release_year=payload.release_year,
        image_url=payload.image_url,
        rating=payload.rating,
        logo_url=payload.logo_url,
        backdrop_url=payload.backdrop_url,
        screenshots=payload.screenshots,
        source_format=payload.source_format,
        publication_status=payload.publication_status,
        external_source=payload.external_source,
        external_id=payload.external_id,
    )
    item, _ = media_service.upsert_imported_media(db, create_payload)
    return media_service.media_item_to_read(item)


@router.get("", response_model=ImportJobListResponse)
def list_import_jobs(svc: ImportService = Depends(get_import_service)) -> ImportJobListResponse:
    jobs = svc.list_jobs()
    return ImportJobListResponse(
        items=[import_job_to_read(job) for job in jobs], total=len(jobs)
    )


@router.get("/{job_id}", response_model=ImportJobRead)
def get_import_job(job_id: str, svc: ImportService = Depends(get_import_service)) -> ImportJobRead:
    try:
        return import_job_to_read(svc.get_job(job_id))
    except UnknownImportJobError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{job_id}/run", response_model=ImportJobRead)
def run_import_job(
    job_id: str,
    payload: ImportRunRequest | None = None,
    db: Session = Depends(get_db),
    svc: ImportService = Depends(get_import_service),
) -> ImportJobRead:
    try:
        job = svc.get_job(job_id)
    except UnknownImportJobError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    health = svc.health_for(job.source)
    if health.status != AdapterHealthStatus.AVAILABLE:
        raise HTTPException(
            status_code=501,
            detail=(
                f"Adapter '{job.source}' is not available "
                f"(status: {health.status.value}). {health.detail or ''}"
            ).strip(),
        )

    try:
        job = svc.run(
            job_id,
            sink=DbImportSink(db),
            page_limit=payload.page_limit if payload is not None else None,
        )
    except InvalidImportStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return import_job_to_read(job)


@router.post("/{job_id}/pause", response_model=ImportJobRead)
def pause_import_job(job_id: str, svc: ImportService = Depends(get_import_service)) -> ImportJobRead:
    try:
        job = svc.pause(job_id)
    except UnknownImportJobError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidImportStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return import_job_to_read(job)


@router.post("/{job_id}/cancel", response_model=ImportJobRead)
def cancel_import_job(job_id: str, svc: ImportService = Depends(get_import_service)) -> ImportJobRead:
    try:
        job = svc.cancel(job_id)
    except UnknownImportJobError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidImportStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return import_job_to_read(job)

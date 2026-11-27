"""Media item endpoints: list/search, detail, create, library PATCH."""

from __future__ import annotations

import base64
import binascii
import math
import re
from typing import Annotated
import uuid

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.config import DATA_DIR
from app.database.models import CategoryCode
from app.database.session import get_db
from app.importers.base import resolve_outbound_proxy
from app.schemas.media import (
    FormatCountRead,
    ImageUploadRequest,
    ImageUploadResponse,
    LibraryEntryRead,
    LibraryEntryUpdate,
    MediaItemCreate,
    MediaItemRead,
    MediaListResponse,
    PublicationStatusFilterParam,
    ReleaseStateParam,
    SortField,
    SortOrder,
    StatusFilterParam,
)
from app.services import media as media_service

router = APIRouter(prefix="/media", tags=["media"])


@router.get("", response_model=MediaListResponse)
def list_media(
    q: Annotated[str | None, Query(description="Поиск по названиям (RU/оригинал/EN)")] = None,
    category: Annotated[CategoryCode | None, Query(description="Код категории")] = None,
    status: Annotated[StatusFilterParam | None, Query(description="Фильтр по статусу библиотеки")] = None,
    is_favorite: Annotated[bool | None, Query(description="Только избранное / не избранное")] = None,
    include_archived: Annotated[
        bool, Query(description="Включать скрытые со статусом 'Не хочу'")
    ] = False,
    year: Annotated[int | None, Query(ge=1800, le=2100, description="Конкретный год выхода")] = None,
    year_from: Annotated[int | None, Query(ge=1800, le=2100, description="Год выхода от")] = None,
    year_to: Annotated[int | None, Query(ge=1800, le=2100, description="Год выхода до")] = None,
    release_state: Annotated[
        ReleaseStateParam | None, Query(description="Фильтр по выходу: released / unreleased")
    ] = None,
    publication_status: Annotated[
        PublicationStatusFilterParam | None,
        Query(description="Фильтр по статусу выпуска (completed, ongoing, hiatus, cancelled)"),
    ] = None,
    source_format: Annotated[
        str | None,
        Query(max_length=32, description="Фильтр по формату (manga, manhwa, manhua, comic, web_comic и т.д.)"),
    ] = None,
    sort: Annotated[SortField, Query(description="Поле сортировки")] = media_service.DEFAULT_SORT_FIELD,
    order: Annotated[SortOrder, Query(description="Направление сортировки")] = media_service.DEFAULT_SORT_ORDER,
    page: Annotated[int, Query(ge=1, description="Номер страницы")] = 1,
    page_size: Annotated[int, Query(ge=1, le=100, description="Размер страницы")] = 20,
    db: Session = Depends(get_db),
) -> MediaListResponse:
    items, total = media_service.list_media(
        db,
        q=q,
        category=category,
        status=status,
        is_favorite=is_favorite,
        include_archived=include_archived,
        year=year,
        year_from=year_from,
        year_to=year_to,
        release_state=release_state,
        publication_status=publication_status,
        source_format=source_format,
        sort=sort,
        order=order,
        page=page,
        page_size=page_size,
    )
    return MediaListResponse(
        items=[media_service.media_item_to_read(item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
        pages=math.ceil(total / page_size) if total else 0,
    )


@router.post("", response_model=MediaItemRead, status_code=status.HTTP_201_CREATED)
def create_media(payload: MediaItemCreate, db: Session = Depends(get_db)) -> MediaItemRead:
    item = media_service.create_media(db, payload)
    return media_service.media_item_to_read(item)


UPLOADS_DIR = DATA_DIR / "uploads"
MAX_UPLOAD_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
_UPLOAD_FILENAME_RE = re.compile(r"^[a-f0-9]{32}\.(?:jpg|png|webp|gif|avif)$")
_UPLOAD_MIME_BY_EXT: dict[str, str] = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "gif": "image/gif",
    "avif": "image/avif",
}


def _detect_image_format(raw: bytes) -> tuple[str, str] | None:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "gif", "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp", "image/webp"
    if len(raw) >= 12 and raw[4:8] == b"ftyp" and raw[8:12] in (b"avif", b"avis"):
        return "avif", "image/avif"
    return None


@router.post("/upload-image", response_model=ImageUploadResponse, status_code=status.HTTP_201_CREATED)
def upload_media_image(payload: ImageUploadRequest) -> ImageUploadResponse:
    """Save a user-uploaded cover or screenshot image locally under data/uploads/."""
    raw_b64 = payload.data_base64.strip()
    if raw_b64.startswith("data:") and "," in raw_b64:
        raw_b64 = raw_b64.split(",", 1)[1].strip()
    try:
        raw_bytes = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Некорректные данные изображения (base64).") from exc

    if not raw_bytes:
        raise HTTPException(status_code=422, detail="Пустой файл изображения.")
    if len(raw_bytes) > MAX_UPLOAD_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Изображение превышает лимит 10 МБ.")

    detected = _detect_image_format(raw_bytes)
    if detected is None:
        raise HTTPException(
            status_code=422,
            detail="Неподдерживаемый формат. Поддерживаются JPG, PNG, WebP, GIF и AVIF.",
        )

    ext, mime = detected
    file_name = f"{uuid.uuid4().hex}.{ext}"
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    (UPLOADS_DIR / file_name).write_bytes(raw_bytes)
    return ImageUploadResponse(
        url=f"/api/v1/media/uploads/{file_name}",
        filename=file_name,
        size_bytes=len(raw_bytes),
        content_type=mime,
    )


@router.get("/uploads/{file_name}")
def get_uploaded_media_image(file_name: str) -> FileResponse:
    """Serve a locally uploaded cover/screenshot image."""
    if not _UPLOAD_FILENAME_RE.fullmatch(file_name):
        raise HTTPException(status_code=422, detail="Недопустимое имя файла изображения.")
    target = (UPLOADS_DIR / file_name).resolve()
    try:
        target.relative_to(UPLOADS_DIR.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Недопустимый путь файла.") from exc
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Изображение не найдено.")
    ext = file_name.rsplit(".", 1)[-1].lower()
    return FileResponse(
        target,
        media_type=_UPLOAD_MIME_BY_EXT.get(ext, "application/octet-stream"),
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


_TMDB_IMAGE_SIZES = {"w500", "w1280", "original"}
_TMDB_IMAGE_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


@router.get("/tmdb-image/{size}/{file_name}")
def proxy_tmdb_image(size: str, file_name: str) -> Response:
    """Proxy TMDB poster/backdrop images through the configured outbound proxy."""
    if size not in _TMDB_IMAGE_SIZES or not _TMDB_IMAGE_NAME_RE.fullmatch(file_name):
        raise HTTPException(status_code=422, detail="Invalid TMDB image path")

    url = f"https://image.tmdb.org/t/p/{size}/{file_name}"
    try:
        with httpx.Client(
            proxy=resolve_outbound_proxy(),
            trust_env=False,
            timeout=15.0,
        ) as client:
            upstream = client.get(url)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"TMDB image fetch failed: {exc}") from exc

    if upstream.status_code != 200:
        raise HTTPException(status_code=404, detail="Image not found")

    return Response(
        content=upstream.content,
        media_type=upstream.headers.get("content-type", "image/jpeg"),
        headers={"Cache-Control": "public, max-age=86400"},
    )


_MANGADEX_ID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")
_MANGADEX_FILE_RE = re.compile(r"^[A-Za-z0-9._-]+$")


@router.get("/mangadex-cover/{manga_id}/{file_name}")
def proxy_mangadex_cover(manga_id: str, file_name: str) -> Response:
    """Proxy MangaDex cover images without sending browser Referer headers."""
    if not _MANGADEX_ID_RE.fullmatch(manga_id) or not _MANGADEX_FILE_RE.fullmatch(file_name):
        raise HTTPException(status_code=422, detail="Invalid MangaDex cover path")

    url = f"https://uploads.mangadex.org/covers/{manga_id}/{file_name}"
    headers = {"User-Agent": "MediaVault/1.0 (local-catalog)"}
    upstream: httpx.Response | None = None

    proxy = resolve_outbound_proxy()
    if proxy:
        try:
            with httpx.Client(proxy=proxy, trust_env=False, timeout=15.0) as client:
                upstream = client.get(url, headers=headers)
        except httpx.HTTPError:
            upstream = None

    if upstream is None:
        try:
            with httpx.Client(trust_env=False, timeout=15.0) as client:
                upstream = client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise HTTPException(
                status_code=502, detail=f"MangaDex cover fetch failed: {exc}"
            ) from exc

    if upstream.status_code != 200:
        raise HTTPException(status_code=404, detail="Cover image not found")

    return Response(
        content=upstream.content,
        media_type=upstream.headers.get("content-type", "image/jpeg"),
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/years", response_model=list[int])
def list_media_years(
    category: Annotated[CategoryCode | None, Query(description="Код категории")] = None,
    db: Session = Depends(get_db),
) -> list[int]:
    return media_service.list_available_years(db, category=category)


@router.get("/formats", response_model=list[FormatCountRead])
def list_media_formats(
    category: Annotated[CategoryCode | None, Query(description="Код категории")] = None,
    include_archived: Annotated[bool, Query(description="Включать скрытые со статусом 'Не хочу'")] = False,
    db: Session = Depends(get_db),
) -> list[FormatCountRead]:
    rows = media_service.list_available_formats(
        db, category=category, include_archived=include_archived
    )
    return [FormatCountRead(format=fmt, count=cnt) for fmt, cnt in rows]


@router.get("/{media_id}", response_model=MediaItemRead)
def get_media(media_id: int, db: Session = Depends(get_db)) -> MediaItemRead:
    item = media_service.get_media(db, media_id)
    return media_service.media_item_to_read(item)


@router.patch("/{media_id}/library", response_model=LibraryEntryRead)
def update_library(
    media_id: int, payload: LibraryEntryUpdate, db: Session = Depends(get_db)
) -> LibraryEntryRead:
    if not payload.model_fields_set:
        raise HTTPException(
            status_code=422,
            detail="At least one of status, is_favorite, personal_note is required.",
        )
    entry = media_service.update_library(db, media_id, payload)
    return media_service.library_entry_to_read(entry, media_id)

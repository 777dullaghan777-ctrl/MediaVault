"""Backup endpoints: create, validate, restore.

The router is intentionally NOT mounted in ``app.main`` — the parent task
integrates it (``app.include_router(backup_router, prefix=API_V1_PREFIX)``),
which yields ``/api/v1/backup/...``.

Contract notes
--------------
* A request never carries a path, only a ``name`` of an archive that already
  lives in the backup directory; the name is validated against a strict
  file-name pattern and resolved inside that directory.
* ``POST /backup/restore`` replaces the live database file. It therefore
  requires ``confirm: true`` explicitly, validates the archive end to end
  before touching anything, keeps a copy of the previous database and returns
  422 with a ``problems`` list when the archive is not restorable.
* The SQLAlchemy connection pool is disposed right before the swap so no
  pooled connection keeps writing to the replaced file. The application keeps
  working on the new file afterwards; a restart is not required but is a
  reasonable thing to ask for in a desktop launcher.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import ValidationError

from app.config import DATA_DIR, settings
from app.schemas.backup import (
    BackupCreateRequest,
    BackupCreateResponse,
    BackupInfo,
    BackupListResponse,
    BackupManifest,
    BackupRestoreRequest,
    BackupRestoreResponse,
    BackupTargetRequest,
    BackupValidationResponse,
    BackupValidateRequest,
    manifest_from_dict,
)
from app.services import backup_service
from app.services.backup_service import (
    BackupError,
    BackupRestoreError,
    BackupSourceError,
    BackupValidationError,
    sqlite_path_from_url,
)

router = APIRouter(prefix="/backup", tags=["backup"])


# --- dependencies -----------------------------------------------------------


def get_backup_dir() -> Path:
    """Directory that holds the archives; created on first access."""
    directory = DATA_DIR / "backups"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def get_database_path() -> Path:
    """File-backed database that is being protected."""
    database_path = sqlite_path_from_url(settings.database_url)
    if database_path is None:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="backup requires a file-based SQLite database",
        )
    return database_path


# --- helpers ----------------------------------------------------------------


def _resolve_archive(name: str, directory: Path) -> Path:
    """Map a validated archive name to a path inside ``directory``."""
    if Path(name).name != name:  # a separator slipped through
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="name must not contain path separators",
        )
    base = directory.resolve()
    candidate = (base / name).resolve()
    if candidate.parent != base:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="name must stay inside the backup directory",
        )
    return candidate


def _manifest_or_problem(
    report: backup_service.ValidationReport,
) -> tuple[BackupManifest | None, list[str]]:
    """Convert a validated manifest to the DTO, reporting shape mismatches."""
    try:
        return manifest_from_dict(report.manifest), list(report.problems)
    except ValidationError as exc:
        problems = list(report.problems)
        problems.append(f"manifest does not match the documented schema: {exc.error_count()} issue(s)")
        return None, problems


def _engine_release_hook(database_path: Path):
    """Return a callback that disposes the pool when it points at this file."""

    def release() -> None:
        # Imported lazily: importing the API module must not create engines.
        from app.database.session import engine

        configured = sqlite_path_from_url(settings.database_url)
        if configured is None:
            return
        try:
            if Path(configured).resolve() != Path(database_path).resolve():
                return
        except OSError:  # pragma: no cover - defensive
            return
        engine.dispose()

    return release


def _validation_response(name: str, report: backup_service.ValidationReport) -> BackupValidationResponse:
    manifest, problems = _manifest_or_problem(report)
    return BackupValidationResponse(
        name=name,
        valid=report.valid and not problems,
        problems=problems,
        manifest=manifest,
        archive_sha256=report.archive_sha256,
        archive_size_bytes=report.archive_size_bytes,
        database_sha256=report.database_sha256,
        database_size_bytes=report.database_size_bytes,
        schema_version=report.schema_version,
        counts=report.counts,
        entries=report.entries,
    )


# --- endpoints --------------------------------------------------------------


@router.get("", response_model=BackupListResponse)
def list_backups(directory: Path = Depends(get_backup_dir)) -> BackupListResponse:
    archives = backup_service.list_archives(directory)
    return BackupListResponse(
        items=[
            BackupInfo(
                name=archive.name,
                size_bytes=archive.size_bytes,
                modified_at=archive.modified_at,
            )
            for archive in archives
        ],
        total=len(archives),
    )


@router.post(
    "/create",
    response_model=BackupCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_backup_archive(
    payload: BackupCreateRequest | None = None,
    database_path: Path = Depends(get_database_path),
    directory: Path = Depends(get_backup_dir),
) -> BackupCreateResponse:
    request = payload or BackupCreateRequest()
    timestamp = backup_service.utc_now().strftime("%Y%m%d-%H%M%S")
    name = f"mediavault-{timestamp}-{uuid.uuid4().hex[:6]}.zip"
    archive_path = directory / name

    try:
        report = backup_service.create_backup(
            database_path,
            archive_path,
            app_version=request.app_version or backup_service.APP_VERSION,
            note=request.note,
        )
    except BackupSourceError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except BackupError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc

    manifest, problems = _manifest_or_problem(
        backup_service.ValidationReport(
            archive_path=report.archive_path,
            valid=True,
            manifest=report.manifest,
        )
    )
    if manifest is None:  # pragma: no cover - create_backup builds the manifest
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="; ".join(problems) or "created archive has an unusable manifest",
        )

    return BackupCreateResponse(
        name=name,
        archive_sha256=report.archive_sha256,
        archive_size_bytes=report.archive_size_bytes,
        database_sha256=report.database_sha256,
        database_size_bytes=report.database_size_bytes,
        manifest=manifest,
    )


@router.post("/validate", response_model=BackupValidationResponse)
def validate_backup_archive(
    payload: BackupValidateRequest,
    directory: Path = Depends(get_backup_dir),
) -> BackupValidationResponse:
    archive_path = _resolve_archive(payload.name, directory)
    if not archive_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"archive not found: {payload.name}",
        )
    try:
        report = backup_service.validate_archive(archive_path)
    except BackupError as exc:  # pragma: no cover - missing file handled above
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc
    return _validation_response(payload.name, report)


@router.post("/restore", response_model=BackupRestoreResponse)
def restore_backup_archive(
    payload: BackupRestoreRequest,
    database_path: Path = Depends(get_database_path),
    directory: Path = Depends(get_backup_dir),
) -> BackupRestoreResponse:
    if payload.confirm is not True:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": "restore replaces the live database; send confirm=true",
                "problems": [],
            },
        )

    archive_path = _resolve_archive(payload.name, directory)
    if not archive_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"archive not found: {payload.name}",
        )

    try:
        report = backup_service.restore_backup(
            archive_path,
            database_path,
            before_replace=_engine_release_hook(database_path),
        )
    except BackupValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "message": (
                    "archive failed validation; the current database was not modified"
                ),
                "problems": exc.problems,
            },
        ) from exc
    except BackupRestoreError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"message": str(exc), "problems": []},
        ) from exc
    except BackupError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)
        ) from exc

    manifest, problems = _manifest_or_problem(
        backup_service.ValidationReport(
            archive_path=archive_path, valid=True, manifest=report.manifest
        )
    )
    if manifest is None:  # pragma: no cover - the archive was validated already
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"message": "restored archive has an unusable manifest", "problems": problems},
        )

    return BackupRestoreResponse(
        name=payload.name,
        restored=report.restored,
        database_sha256=report.database_sha256,
        database_size_bytes=report.database_size_bytes,
        schema_version=report.schema_version,
        counts=report.counts,
        previous_copy=str(report.previous_copy) if report.previous_copy else None,
        manifest=manifest,
    )

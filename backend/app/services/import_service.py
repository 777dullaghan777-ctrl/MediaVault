"""Import job orchestration with optional SQLite persistence for jobs, cursors and history.

When ``session_factory`` is provided (used by the live FastAPI router), jobs,
sync cursors and sync history are persisted in SQLite tables
(``import_jobs``, ``sync_cursors``, ``sync_history``) so state survives
restarts. When ``session_factory`` is ``None``, the service keeps state in
memory for isolated unit tests.
"""

from __future__ import annotations

import json
import math
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc as sa_desc
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import ImportJobRecord, SyncCursorRecord, SyncHistoryRecord
from app.importers.base import (
    AdapterHealth,
    EligibilityHook,
    ErrorClassifier,
    ImportAdapter,
    ImportErrorKind,
    NormalizedItem,
    PageCursor,
    RateLimitPolicy,
    default_error_classifier,
)
from app.schemas.imports import (
    ImportJobError,
    ImportJobRead,
    ImportJobStatus,
    ImportStage,
    SyncCursorRead,
    SyncHistoryRead,
)
from app.schemas.media import MediaItemCreate
from app.services.media import upsert_imported_media

__all__ = [
    "DbImportSink",
    "ImportJob",
    "ImportService",
    "InvalidImportStateError",
    "PersistOutcome",
    "UnknownImportJobError",
    "UnknownImportSourceError",
    "compute_auto_max_pages",
    "import_job_to_read",
]


def compute_auto_max_pages(max_items: int, page_size: int) -> int:
    """Compute an automatic page safety budget from max_items and page_size."""
    return min(1000, max(5, math.ceil(max_items / max(1, page_size)) * 3 + 2))


class UnknownImportSourceError(Exception):
    """No adapter is registered under the requested source code."""


class UnknownImportJobError(Exception):
    """No job exists with the requested id."""


class InvalidImportStateError(Exception):
    """The requested transition is invalid for the job's current status."""


#: Outcome of persisting one normalized item.
PersistOutcome = Literal["created", "existing"]


class ImportSink:
    """Where normalized items go. Tests can substitute an in-memory sink."""

    def persist(self, item: NormalizedItem) -> PersistOutcome:
        raise NotImplementedError


class ImportJob(BaseModel):
    """State of one import job."""

    id: str
    source: str
    scope: str
    status: ImportJobStatus = ImportJobStatus.QUEUED
    page_size: int
    max_items: int
    max_pages: int
    checkpoint: PageCursor
    pages_fetched: int = 0
    retries: int = 0
    items_seen: int = 0
    items_imported: int = 0
    items_existing: int = 0
    items_skipped: int = 0
    items_failed: int = 0
    errors: list[ImportJobError] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    finished_at: datetime | None = None


def import_job_to_read(job: ImportJob) -> ImportJobRead:
    return ImportJobRead(
        id=job.id,
        source=job.source,
        scope=job.scope,
        status=job.status,
        page_size=job.page_size,
        max_items=job.max_items,
        max_pages=job.max_pages,
        checkpoint=job.checkpoint,
        pages_fetched=job.pages_fetched,
        retries=job.retries,
        items_seen=job.items_seen,
        items_imported=job.items_imported,
        items_existing=job.items_existing,
        items_skipped=job.items_skipped,
        items_failed=job.items_failed,
        errors=list(job.errors),
        created_at=job.created_at,
        updated_at=job.updated_at,
        finished_at=job.finished_at,
    )


class DbImportSink(ImportSink):
    """Persists or refreshes normalized items without touching ``user_library``.

    Uses ``upsert_imported_media`` so the v1 classification rule (anime movie ->
    animation) and metadata refresh on re-import never modify user status,
    favorite, or personal note.
    """

    def __init__(self, db: Session):
        self._db = db

    def persist(self, item: NormalizedItem) -> PersistOutcome:
        payload = MediaItemCreate(
            category=item.effective_category(),
            title_ru=item.title_ru,
            title_original=item.title_original,
            title_en=item.title_en,
            alt_titles=item.alt_titles,
            description=item.description,
            release_date=item.release_date,
            release_year=item.release_year,
            image_url=item.image_url,
            rating=item.rating,
            logo_url=item.logo_url,
            backdrop_url=item.backdrop_url,
            screenshots=list(item.screenshots),
            source_format=item.source_format,
            publication_status=item.publication_status,
            external_source=item.external_source,
            external_id=item.external_id,
        )
        try:
            _, outcome = upsert_imported_media(self._db, payload)
        except HTTPException as exc:
            if exc.status_code == 409:
                return "existing"
            raise
        return outcome


class _Control:
    """Pause/cancel signals for a running job (set from inside callbacks)."""

    def __init__(self) -> None:
        self.pause_requested = False
        self.cancel_requested = False

    def reset(self) -> None:
        self.pause_requested = False
        self.cancel_requested = False


def _record_to_job(rec: ImportJobRecord) -> ImportJob:
    raw_errors = json.loads(rec.errors_json or "[]")
    errors = [ImportJobError.model_validate(err) for err in raw_errors]
    return ImportJob(
        id=rec.id,
        source=rec.source,
        scope=rec.scope,
        status=ImportJobStatus(rec.status),
        page_size=rec.page_size,
        max_items=rec.max_items,
        max_pages=rec.max_pages,
        checkpoint=PageCursor(
            page=rec.checkpoint_page,
            page_size=rec.checkpoint_page_size,
            token=rec.checkpoint_token,
        ),
        pages_fetched=rec.pages_fetched,
        retries=rec.retries,
        items_seen=rec.items_seen,
        items_imported=rec.items_imported,
        items_existing=rec.items_existing,
        items_skipped=rec.items_skipped,
        items_failed=rec.items_failed,
        errors=errors,
        created_at=rec.created_at,
        updated_at=rec.updated_at,
        finished_at=rec.finished_at,
    )


class ImportService:
    """Orchestration of bounded popular/incremental import jobs."""

    def __init__(
        self,
        *,
        error_classifier: ErrorClassifier | None = None,
        retry_delay_seconds: float = 1.0,
        sleep: Callable[[float], None] = time.sleep,
        max_page_retries: int = 3,
        max_item_retries: int = 2,
        max_recorded_errors: int = 50,
        session_factory: Callable[[], Session] | None = None,
    ) -> None:
        self._error_classifier: ErrorClassifier = error_classifier or default_error_classifier
        self._retry_delay_seconds = retry_delay_seconds
        self._sleep = sleep
        self._max_page_retries = max_page_retries
        self._max_item_retries = max_item_retries
        self._max_recorded_errors = max_recorded_errors
        self._session_factory = session_factory
        self._adapters: dict[str, ImportAdapter] = {}
        self._jobs: dict[str, ImportJob] = {}
        self._control: dict[str, _Control] = {}

    # --- registry ------------------------------------------------------------

    def register_adapter(self, adapter: ImportAdapter) -> None:
        self._adapters[adapter.source] = adapter

    def adapters(self) -> list[ImportAdapter]:
        return list(self._adapters.values())

    def adapter_health(self) -> list[AdapterHealth]:
        return [adapter.health() for adapter in self._adapters.values()]

    def health_for(self, source: str) -> AdapterHealth:
        return self._require_adapter(source).health()

    def get_adapter(self, source: str) -> ImportAdapter:
        return self._require_adapter(source)

    # --- persistence helpers -------------------------------------------------

    def _save_job(self, job: ImportJob) -> None:
        self._jobs[job.id] = job
        if self._session_factory is None:
            return
        with self._session_factory() as db:
            rec = db.get(ImportJobRecord, job.id)
            errors_json = json.dumps(
                [err.model_dump(mode="json") for err in job.errors], ensure_ascii=False
            )
            if rec is None:
                rec = ImportJobRecord(
                    id=job.id,
                    source=job.source,
                    scope=job.scope,
                    status=job.status.value,
                    page_size=job.page_size,
                    max_items=job.max_items,
                    max_pages=job.max_pages,
                    checkpoint_page=job.checkpoint.page,
                    checkpoint_page_size=job.checkpoint.page_size,
                    checkpoint_token=job.checkpoint.token,
                    pages_fetched=job.pages_fetched,
                    retries=job.retries,
                    items_seen=job.items_seen,
                    items_imported=job.items_imported,
                    items_existing=job.items_existing,
                    items_skipped=job.items_skipped,
                    items_failed=job.items_failed,
                    errors_json=errors_json,
                    created_at=job.created_at,
                    updated_at=job.updated_at,
                    finished_at=job.finished_at,
                )
                db.add(rec)
            else:
                rec.status = job.status.value
                rec.checkpoint_page = job.checkpoint.page
                rec.checkpoint_page_size = job.checkpoint.page_size
                rec.checkpoint_token = job.checkpoint.token
                rec.pages_fetched = job.pages_fetched
                rec.retries = job.retries
                rec.items_seen = job.items_seen
                rec.items_imported = job.items_imported
                rec.items_existing = job.items_existing
                rec.items_skipped = job.items_skipped
                rec.items_failed = job.items_failed
                rec.errors_json = errors_json
                rec.updated_at = job.updated_at
                rec.finished_at = job.finished_at
            db.commit()

    def _load_job(self, job_id: str) -> ImportJob | None:
        if job_id in self._jobs:
            return self._jobs[job_id]
        if self._session_factory is None:
            return None
        with self._session_factory() as db:
            rec = db.get(ImportJobRecord, job_id)
            if rec is None:
                return None
            job = _record_to_job(rec)
            self._jobs[job.id] = job
            self._control.setdefault(job.id, _Control())
            return job

    def _record_sync_outcome(self, job: ImportJob) -> None:
        if self._session_factory is None:
            return
        with self._session_factory() as db:
            history = SyncHistoryRecord(
                job_id=job.id,
                source=job.source,
                scope=job.scope,
                status=job.status.value,
                items_seen=job.items_seen,
                items_imported=job.items_imported,
                items_existing=job.items_existing,
                items_skipped=job.items_skipped,
                items_failed=job.items_failed,
                started_at=job.created_at,
                finished_at=job.finished_at,
                detail=job.errors[0].message if job.errors else None,
            )
            db.add(history)

            if job.status in (ImportJobStatus.COMPLETED, ImportJobStatus.PARTIAL):
                now = datetime.utcnow()
                cursor_key = (
                    f"{job.source}:{job.checkpoint.token[4:].split(':')[0]}"
                    if job.checkpoint.token and job.checkpoint.token.startswith("cat:")
                    else job.source
                )
                cursor = db.get(SyncCursorRecord, cursor_key)
                completeness = "partial" if job.items_seen >= job.max_items else "complete"
                if cursor is None:
                    cursor = SyncCursorRecord(
                        source=cursor_key,
                        last_synced_at=now,
                        cursor_token=job.checkpoint.token,
                        last_page=job.checkpoint.page,
                        completeness=completeness,
                        updated_at=now,
                    )
                    db.add(cursor)
                else:
                    cursor.last_synced_at = now
                    cursor.cursor_token = job.checkpoint.token
                    cursor.last_page = job.checkpoint.page
                    cursor.completeness = completeness
                    cursor.updated_at = now
            db.commit()

    def list_cursors(self) -> list[SyncCursorRead]:
        if self._session_factory is None:
            return []
        with self._session_factory() as db:
            rows = db.scalars(select(SyncCursorRecord).order_by(SyncCursorRecord.source)).all()
            return [
                SyncCursorRead(
                    source=r.source,
                    last_synced_at=r.last_synced_at,
                    cursor_token=r.cursor_token,
                    last_page=r.last_page,
                    completeness=r.completeness,
                    updated_at=r.updated_at,
                )
                for r in rows
            ]

    def list_history(self, *, limit: int = 30) -> list[SyncHistoryRead]:
        if self._session_factory is None:
            return []
        with self._session_factory() as db:
            rows = db.scalars(
                select(SyncHistoryRecord)
                .order_by(sa_desc(SyncHistoryRecord.id))
                .limit(limit)
            ).all()
            return [
                SyncHistoryRead(
                    id=r.id,
                    job_id=r.job_id,
                    source=r.source,
                    scope=r.scope,
                    status=r.status,
                    items_seen=r.items_seen,
                    items_imported=r.items_imported,
                    items_existing=r.items_existing,
                    items_skipped=r.items_skipped,
                    items_failed=r.items_failed,
                    started_at=r.started_at,
                    finished_at=r.finished_at,
                    detail=r.detail,
                )
                for r in rows
            ]

    def _get_last_synced_at(self, source: str) -> datetime | None:
        if self._session_factory is None:
            return None
        with self._session_factory() as db:
            cursor = db.get(SyncCursorRecord, source)
            return cursor.last_synced_at if cursor is not None else None

    # --- job lifecycle ---------------------------------------------------------

    def create_job(
        self,
        source: str,
        *,
        scope: str = "popular",
        category: Any | None = None,
        page_size: int = 20,
        max_items: int = 100,
        max_pages: int | None = None,
        initial_token: str | None = None,
    ) -> ImportJob:
        self._require_adapter(source)
        resolved_max_pages = (
            max_pages if max_pages is not None else compute_auto_max_pages(max_items, page_size)
        )
        cat_value = (
            category.value if hasattr(category, "value") else category
        ) if category is not None else None
        if initial_token is None and cat_value is not None:
            initial_token = f"cat:{cat_value}"
        elif initial_token is None and scope == "incremental":
            last_synced = self._get_last_synced_at(source)
            if last_synced is not None:
                ts = int(last_synced.replace(tzinfo=UTC).timestamp())
                initial_token = f"since:{ts}"
        job = ImportJob(
            id=uuid.uuid4().hex,
            source=source,
            scope=scope,
            page_size=page_size,
            max_items=max_items,
            max_pages=resolved_max_pages,
            checkpoint=PageCursor(page=1, page_size=page_size, token=initial_token),
        )
        self._control[job.id] = _Control()
        self._save_job(job)
        return job

    def get_job(self, job_id: str) -> ImportJob:
        return self._require_job(job_id)

    def list_jobs(self) -> list[ImportJob]:
        if self._session_factory is not None:
            with self._session_factory() as db:
                rows = db.scalars(
                    select(ImportJobRecord).order_by(sa_desc(ImportJobRecord.created_at))
                ).all()
                jobs: list[ImportJob] = []
                for rec in rows:
                    job = _record_to_job(rec)
                    self._jobs[job.id] = job
                    self._control.setdefault(job.id, _Control())
                    jobs.append(job)
                return jobs
        return [self._jobs[job_id] for job_id in sorted(self._jobs)]

    def pause(self, job_id: str) -> ImportJob:
        job = self._require_job(job_id)
        if job.status == ImportJobStatus.QUEUED:
            job.status = ImportJobStatus.PAUSED
            self._touch(job)
            return job
        if job.status == ImportJobStatus.RUNNING:
            self._control.setdefault(job.id, _Control()).pause_requested = True
            return job
        raise InvalidImportStateError(f"Cannot pause a job in status '{job.status}'")

    def cancel(self, job_id: str) -> ImportJob:
        job = self._require_job(job_id)
        if job.status in (ImportJobStatus.QUEUED, ImportJobStatus.PAUSED):
            job.status = ImportJobStatus.CANCELLED
            job.finished_at = datetime.utcnow()
            self._touch(job)
            self._record_sync_outcome(job)
            return job
        if job.status == ImportJobStatus.RUNNING:
            self._control.setdefault(job.id, _Control()).cancel_requested = True
            return job
        raise InvalidImportStateError(f"Cannot cancel a job in status '{job.status}'")

    def create_incremental_sync_job(
        self,
        source: str,
        *,
        category: Any | None = None,
        page_size: int = 20,
        max_items: int = 60,
        max_pages: int | None = None,
    ) -> ImportJob:
        cat_value = (
            category.value if hasattr(category, "value") else category
        ) if category is not None else None
        cursor_key = f"{source}:{cat_value}" if cat_value is not None else source
        last_synced = self._get_last_synced_at(cursor_key)
        token: str | None = f"cat:{cat_value}" if cat_value is not None else None
        scope = "popular"
        if last_synced is not None:
            if token is None:
                ts = int(last_synced.replace(tzinfo=UTC).timestamp())
                token = f"since:{ts}"
            scope = "incremental"
        return self.create_job(
            source,
            scope=scope,
            category=cat_value,
            page_size=page_size,
            max_items=max_items,
            max_pages=max_pages,
            initial_token=token,
        )

    def run(
        self,
        job_id: str,
        *,
        sink: ImportSink,
        page_limit: int | None = None,
    ) -> ImportJob:
        """Process pages of a queued or paused job.

        ``page_limit`` bounds this call to at most that many fetched pages
        (used for batching); the job is then left ``paused`` at its
        checkpoint.
        """
        job = self._require_job(job_id)
        if job.status not in (ImportJobStatus.QUEUED, ImportJobStatus.PAUSED):
            raise InvalidImportStateError(f"Cannot run a job in status '{job.status}'")

        adapter = self._require_adapter(job.source)
        control = self._control.setdefault(job.id, _Control())
        control.reset()
        job.status = ImportJobStatus.RUNNING
        job.finished_at = None
        self._touch(job)

        eligibility = getattr(adapter, "eligibility", None)
        policy: RateLimitPolicy = getattr(adapter, "rate_limit_policy", RateLimitPolicy())
        pages_this_run = 0

        while True:
            page = self._fetch_page(job, adapter)
            if page is None:  # page fetch failed; the job is already FAILED
                self._record_sync_outcome(job)
                return job

            interrupted = False
            for raw in page.records:
                if control.pause_requested or control.cancel_requested:
                    interrupted = True
                    break
                if job.items_seen >= job.max_items:
                    break
                self._process_record(job, adapter, sink, raw, eligibility)
            self._touch(job)

            if interrupted and (control.pause_requested or control.cancel_requested):
                # Mid-page interrupt: keep the checkpoint at this page.
                return self._finalize(job, control)

            if page.next_cursor is None or job.items_seen >= job.max_items:
                return self._finalize(job, control)

            job.checkpoint = page.next_cursor
            self._touch(job)

            if control.pause_requested or control.cancel_requested:
                return self._finalize(job, control)

            pages_this_run += 1
            if page_limit is not None and pages_this_run >= page_limit:
                return self._finalize(job, control, paused=True)

            if job.pages_fetched >= job.max_pages:
                self._record_error(
                    job,
                    ImportJobError(
                        kind=ImportErrorKind.PERMANENT,
                        stage=ImportStage.ENUMERATE,
                        message=(
                            f"Page budget of {job.max_pages} exhausted while more "
                            "pages remain; aborting to avoid a pagination loop."
                        ),
                    ),
                )
                job.status = ImportJobStatus.FAILED
                job.finished_at = datetime.utcnow()
                self._touch(job)
                self._record_sync_outcome(job)
                return job

            self._sleep(policy.min_interval_seconds)

    # --- internals ----------------------------------------------------------------

    def _require_adapter(self, source: str) -> ImportAdapter:
        adapter = self._adapters.get(source)
        if adapter is None:
            raise UnknownImportSourceError(f"No import adapter registered for source '{source}'")
        return adapter

    def _require_job(self, job_id: str) -> ImportJob:
        job = self._load_job(job_id)
        if job is None:
            raise UnknownImportJobError(f"No import job '{job_id}'")
        return job

    def _touch(self, job: ImportJob) -> None:
        job.updated_at = datetime.utcnow()
        self._save_job(job)

    def _record_error(self, job: ImportJob, error: ImportJobError) -> None:
        if len(job.errors) < self._max_recorded_errors:
            job.errors.append(error)

    def _fetch_page(self, job: ImportJob, adapter: ImportAdapter):
        page, error = self._with_retries(
            job,
            stage=ImportStage.ENUMERATE,
            budget=self._max_page_retries,
            operation=lambda: adapter.enumerate_pages(job.checkpoint),
        )
        if error is not None:
            self._record_error(job, error)
            job.status = ImportJobStatus.FAILED
            job.finished_at = datetime.utcnow()
            self._touch(job)
            return None
        job.pages_fetched += 1
        return page

    def _process_record(
        self,
        job: ImportJob,
        adapter: ImportAdapter,
        sink: ImportSink,
        raw: dict,
        eligibility: EligibilityHook | None,
    ) -> None:
        job.items_seen += 1

        item, error = self._with_retries(
            job,
            stage=ImportStage.NORMALIZE,
            budget=self._max_item_retries,
            operation=lambda: adapter.normalize(raw),
        )
        if error is not None:
            job.items_failed += 1
            self._record_error(job, error)
            return

        if eligibility is not None and not eligibility(item):
            job.items_skipped += 1
            return

        outcome, error = self._with_retries(
            job,
            stage=ImportStage.PERSIST,
            budget=self._max_item_retries,
            operation=lambda: sink.persist(item),
        )
        if error is not None:
            job.items_failed += 1
            self._record_error(job, error)
            return
        if outcome == "created":
            job.items_imported += 1
        else:
            job.items_existing += 1

    def _with_retries(self, job: ImportJob, *, stage: ImportStage, budget: int, operation: Callable):
        """Run ``operation``, retrying transient errors up to ``budget`` times."""
        for attempt in range(budget + 1):
            try:
                return operation(), None
            except Exception as exc:  # noqa: BLE001 - classified below
                kind = self._error_classifier(exc)
                if kind == ImportErrorKind.TRANSIENT and attempt < budget:
                    job.retries += 1
                    self._sleep(self._retry_delay_seconds)
                    continue
                message = str(exc) or exc.__class__.__name__
                return None, ImportJobError(kind=kind, stage=stage, message=message)

    def _finalize(self, job: ImportJob, control: _Control, *, paused: bool = False) -> ImportJob:
        if control.cancel_requested:
            job.status = ImportJobStatus.CANCELLED
        elif control.pause_requested or paused:
            job.status = ImportJobStatus.PAUSED
        elif job.items_failed:
            job.status = ImportJobStatus.PARTIAL
        else:
            job.status = ImportJobStatus.COMPLETED
        if job.status != ImportJobStatus.PAUSED:
            job.finished_at = datetime.utcnow()
        self._touch(job)
        if job.status != ImportJobStatus.PAUSED:
            self._record_sync_outcome(job)
        return job

"""Tests for the v1 import infrastructure.

Covers:
- the typed adapter contract and the safe RAWG/AniList/TMDB stubs (no network),
- normalization rules (anime_movie -> animation, PC-game eligibility),
- the in-memory import job state machine: pagination checkpoints, retry
  classification (transient vs permanent), cancellation and partial
  completion semantics,
- the /imports API endpoints. The router is mounted on a dedicated FastAPI
  test app because ``app.main`` intentionally stays untouched in this task
  (the parent task integrates the router).

All adapters and sinks are fakes: the suite never performs network calls.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api import imports as imports_api
from app.database.bootstrap import bootstrap
from app.database.models import CategoryCode, MediaItem
from app.database.session import SessionLocal
from app.importers.anilist import ANILIST_API_URL, AniListAdapter
from app.importers.base import (
    ANIME_MOVIE_SOURCE_FORMAT,
    AdapterHealthStatus,
    AdapterNotConfiguredError,
    ImportErrorKind,
    ImportAdapter,
    ImportPage,
    NormalizedItem,
    PageCursor,
    PermanentImportError,
    TransientImportError,
    default_error_classifier,
    pc_game_eligibility,
)
from app.importers.rawg import (
    RAWG_API_BASE_URL,
    RAWG_GAMES_PATH,
    RawgAdapter,
)
from app.importers.tmdb import TmdbAdapter
from app.schemas.imports import ImportJobStatus
from app.services.import_service import (
    DbImportSink,
    ImportService,
    InvalidImportStateError,
    UnknownImportJobError,
    UnknownImportSourceError,
)


# --- shared fakes ------------------------------------------------------------


def uid(prefix: str = "it") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _item(external_id: str, **overrides) -> dict:
    """A raw record that FakeAdapter can normalize as-is."""
    payload: dict = {
        "external_source": "fake",
        "external_id": external_id,
        "category": "game",
        "title_ru": f"Пункт {external_id}",
        "platforms": ("pc",),
    }
    payload.update(overrides)
    return payload


class FakeAdapter(ImportAdapter):
    """In-memory adapter: serves fixed pages, records every fetch."""

    source = "fake"

    def __init__(self, pages, *, on_fetch=None):
        self.pages = pages
        self.fetched: list[PageCursor] = []
        self.on_fetch = on_fetch

    def health(self):
        from app.importers.base import AdapterHealth

        return AdapterHealth(source=self.source, status=AdapterHealthStatus.AVAILABLE)

    def enumerate_pages(self, cursor: PageCursor) -> ImportPage:
        self.fetched.append(cursor.model_copy())
        if self.on_fetch is not None:
            self.on_fetch(self)
        records = self.pages[cursor.page - 1]
        next_cursor = (
            PageCursor(page=cursor.page + 1, page_size=cursor.page_size)
            if cursor.page < len(self.pages)
            else None
        )
        return ImportPage(records=records, next_cursor=next_cursor)

    def normalize(self, raw: dict) -> NormalizedItem:
        return NormalizedItem(**raw)


class InMemorySink:
    """Idempotent sink keyed by the normalized external identity."""

    def __init__(self):
        self.items: dict = {}

    def persist(self, item: NormalizedItem) -> str:
        identity = item.external_identity
        if identity in self.items:
            return "existing"
        self.items[identity] = item
        return "created"


class _PauseAfterFirstItemSink(InMemorySink):
    """Pauses the running import job after the first persisted item."""

    def __init__(self, service: ImportService, job_id: str):
        super().__init__()
        self._service = service
        self._job_id = job_id
        self._persisted = 0

    def persist(self, item: NormalizedItem) -> str:
        outcome = super().persist(item)
        self._persisted += 1
        if self._persisted == 1:
            self._service.pause(self._job_id)
        return outcome


def _make_service(adapter: ImportAdapter) -> ImportService:
    service = ImportService(retry_delay_seconds=0.0)
    service.register_adapter(adapter)
    return service


def _make_api_client(service: ImportService | None = None) -> TestClient:
    """FastAPI app carrying only the imports router (main.py stays untouched)."""
    app = FastAPI()
    app.include_router(imports_api.router)
    if service is not None:
        app.dependency_overrides[imports_api.get_import_service] = lambda: service
    return TestClient(app)


@pytest.fixture(scope="session", autouse=True)
def _bootstrapped_db():
    """Ensure the (temp) test database exists for DbImportSink tests."""
    bootstrap()


# --- safe stub adapters ------------------------------------------------------


def test_rawg_stub_declares_official_urls_and_refuses_to_go_live():
    assert RAWG_API_BASE_URL == "https://api.rawg.io/api"
    assert RAWG_GAMES_PATH == "/games"

    unconfigured = RawgAdapter()
    assert unconfigured.health().status == AdapterHealthStatus.NOT_CONFIGURED

    configured = RawgAdapter(api_key=uid("key"))
    health = configured.health()
    assert health.status == AdapterHealthStatus.AVAILABLE
    assert health.source == "rawg"


def test_rawg_stub_without_key_raises_configuration_error():
    adapter = RawgAdapter()
    cursor = PageCursor(page=1, page_size=20)
    with pytest.raises(AdapterNotConfiguredError):
        adapter.enumerate_pages(cursor)
    with pytest.raises(AdapterNotConfiguredError):
        adapter.normalize({"id": 1})


def test_anilist_stub_declares_official_url_and_refuses_to_go_live():
    assert ANILIST_API_URL == "https://graphql.anilist.co"

    adapter = AniListAdapter()
    health = adapter.health()
    assert health.source == "anilist"
    assert health.status == AdapterHealthStatus.AVAILABLE


def test_tmdb_stub_declares_official_urls_and_refuses_to_go_live():
    from app.importers.tmdb import TMDB_API_BASE_URL

    assert TMDB_API_BASE_URL == "https://api.themoviedb.org/3"

    unconfigured = TmdbAdapter()
    assert unconfigured.health().status == AdapterHealthStatus.NOT_CONFIGURED

    configured = TmdbAdapter(access_token=uid("token"))
    assert configured.health().status == AdapterHealthStatus.AVAILABLE

    cursor = PageCursor(page=1, page_size=20)
    with pytest.raises(AdapterNotConfiguredError):
        unconfigured.enumerate_pages(cursor)


def test_default_import_service_registers_active_adapters():
    sources = {adapter.source for adapter in imports_api.service.adapters()}
    assert sources == {"steam", "tmdb", "mangadex"}


# --- normalization & classification ------------------------------------------


def test_anime_movie_source_format_maps_to_animation():
    item = NormalizedItem(
        external_source="anilist",
        external_id=uid("an"),
        category=CategoryCode.ANIME,
        source_format=ANIME_MOVIE_SOURCE_FORMAT,
        title_ru="Принцесса Мононоке",
    )
    assert item.effective_category() == CategoryCode.ANIMATION
    # Identity follows the effective category (the v1 uniqueness rule).
    assert item.external_identity[0] == CategoryCode.ANIMATION


def test_regular_anime_keeps_anime_category():
    item = NormalizedItem(
        external_source="anilist",
        external_id=uid("an"),
        category=CategoryCode.ANIME,
        title_ru="Сериал",
    )
    assert item.effective_category() == CategoryCode.ANIME


def test_pc_game_eligibility_hook():
    assert pc_game_eligibility(NormalizedItem(**_item(uid(), platforms=("pc",)))) is True
    assert (
        pc_game_eligibility(NormalizedItem(**_item(uid(), platforms=("ios", "android")))) is False
    )
    # No platform info -> not enough evidence to reject.
    assert pc_game_eligibility(NormalizedItem(**_item(uid(), platforms=()))) is True


def test_default_error_classifier():
    assert default_error_classifier(TransientImportError("429")) == ImportErrorKind.TRANSIENT
    assert default_error_classifier(PermanentImportError("401")) == ImportErrorKind.PERMANENT
    assert default_error_classifier(AdapterNotConfiguredError("no key")) == ImportErrorKind.PERMANENT
    # Unknown errors are never retried by default.
    assert default_error_classifier(ValueError("boom")) == ImportErrorKind.PERMANENT


# --- service: happy path, eligibility, bounds ---------------------------------


def test_anime_movie_import_persists_into_animation_category():
    external_id = uid("movie")
    adapter = FakeAdapter(pages=[[_item(external_id, category="anime", source_format=ANIME_MOVIE_SOURCE_FORMAT)]])
    service = _make_service(adapter)
    job = service.create_job("fake", page_size=1, max_items=10)

    job = service.run(job.id, sink=DbImportSink(SessionLocal()))

    assert job.status == ImportJobStatus.COMPLETED
    with SessionLocal() as db:
        stored = db.scalar(
            select(MediaItem).where(
                MediaItem.external_source == "fake",
                MediaItem.external_id == external_id,
            )
        )
        assert stored is not None
        assert stored.category.code == "animation"


def test_service_skips_ineligible_items():
    pages = [[
        _item(uid(), platforms=("pc",)),
        _item(uid(), platforms=("ps5", "xbox")),
        _item(uid(), platforms=("pc", "switch")),
    ]]
    adapter = FakeAdapter(pages)
    adapter.eligibility = pc_game_eligibility
    service = _make_service(adapter)
    job = service.create_job("fake")

    job = service.run(job.id, sink=InMemorySink())

    assert job.status == ImportJobStatus.COMPLETED
    assert job.items_imported == 2
    assert job.items_skipped == 1
    assert job.items_failed == 0


def test_max_items_bounds_the_import():
    pages = [[_item(uid()) for _ in range(5)] for _ in range(3)]
    service = _make_service(FakeAdapter(pages))
    job = service.create_job("fake", page_size=5, max_items=7)

    job = service.run(job.id, sink=InMemorySink())

    assert job.items_imported == 7
    assert job.status == ImportJobStatus.COMPLETED
    assert job.pages_fetched == 2  # second page was capped mid-way


# --- pagination checkpoint -----------------------------------------------------


def test_page_limit_pauses_and_checkpoint_advances():
    adapter = FakeAdapter(pages=[[_item(uid())], [_item(uid())], [_item(uid())]])
    service = _make_service(adapter)
    job = service.create_job("fake", page_size=1)

    job = service.run(job.id, sink=InMemorySink(), page_limit=1)

    assert job.status == ImportJobStatus.PAUSED
    assert job.checkpoint == PageCursor(page=2, page_size=1)
    assert job.pages_fetched == 1
    assert job.items_imported == 1
    assert job.finished_at is None


def test_resume_continues_from_checkpoint_without_refetch():
    adapter = FakeAdapter(pages=[[_item(uid())], [_item(uid())], [_item(uid())]])
    service = _make_service(adapter)
    job = service.create_job("fake", page_size=1)
    service.run(job.id, sink=InMemorySink(), page_limit=1)

    job = service.run(job.id, sink=InMemorySink(), page_limit=1)
    assert [cursor.page for cursor in adapter.fetched] == [1, 2]
    assert job.status == ImportJobStatus.PAUSED

    job = service.run(job.id, sink=InMemorySink())
    assert [cursor.page for cursor in adapter.fetched] == [1, 2, 3]
    assert job.status == ImportJobStatus.COMPLETED
    assert job.items_imported == 3


def test_reimported_external_identity_is_idempotent():
    shared = uid("dup")
    adapter = FakeAdapter(pages=[[_item(shared)], [_item(shared)]])
    sink = InMemorySink()
    service = _make_service(adapter)
    job = service.create_job("fake")

    job = service.run(job.id, sink=sink)

    assert job.status == ImportJobStatus.COMPLETED
    assert job.items_imported == 1
    assert job.items_existing == 1
    assert len(sink.items) == 1


def test_db_sink_reports_existing_for_duplicate_identity():
    external_id = uid("db")
    item = NormalizedItem(**_item(external_id))
    sink = DbImportSink(SessionLocal())

    assert sink.persist(item) == "created"
    assert sink.persist(item) == "existing"

    with SessionLocal() as db:
        rows = db.scalars(
            select(MediaItem).where(
                MediaItem.external_source == "fake",
                MediaItem.external_id == external_id,
            )
        ).all()
        assert len(rows) == 1


# --- retry classification ------------------------------------------------------


def test_transient_page_error_is_retried():
    state = {"calls": 0}

    def on_fetch(adapter):
        state["calls"] += 1
        if state["calls"] == 1:
            raise TransientImportError("429 Too Many Requests")

    adapter = FakeAdapter(pages=[[_item(uid())]], on_fetch=on_fetch)
    service = _make_service(adapter)
    job = service.create_job("fake")

    job = service.run(job.id, sink=InMemorySink())

    assert job.status == ImportJobStatus.COMPLETED
    assert job.retries == 1
    assert job.items_imported == 1


def test_transient_page_errors_exhausted_fail_the_job():
    def on_fetch(adapter):
        raise TransientImportError("503 Service Unavailable")

    adapter = FakeAdapter(pages=[[_item(uid())]], on_fetch=on_fetch)
    service = _make_service(adapter)
    job = service.create_job("fake")

    job = service.run(job.id, sink=InMemorySink())

    assert job.status == ImportJobStatus.FAILED
    assert job.pages_fetched == 0
    assert job.items_imported == 0
    assert job.errors
    assert job.errors[0].kind == ImportErrorKind.TRANSIENT
    assert job.errors[0].stage == "enumerate"
    assert job.finished_at is not None


def test_permanent_page_error_fails_without_retry():
    def on_fetch(adapter):
        raise PermanentImportError("401 Unauthorized")

    adapter = FakeAdapter(pages=[[_item(uid())]], on_fetch=on_fetch)
    service = _make_service(adapter)
    job = service.create_job("fake")

    job = service.run(job.id, sink=InMemorySink())

    assert job.status == ImportJobStatus.FAILED
    assert len(adapter.fetched) == 1  # a single attempt, no retry
    assert job.retries == 0
    assert job.errors[0].kind == ImportErrorKind.PERMANENT


def test_unknown_errors_are_permanent_by_default():
    def on_fetch(adapter):
        raise ValueError("surprise")

    adapter = FakeAdapter(pages=[[_item(uid())]], on_fetch=on_fetch)
    service = _make_service(adapter)
    job = service.create_job("fake")

    job = service.run(job.id, sink=InMemorySink())

    assert job.status == ImportJobStatus.FAILED
    assert job.retries == 0
    assert job.errors[0].kind == ImportErrorKind.PERMANENT


def test_custom_error_classifier_hook_reclassifies():
    state = {"calls": 0}

    def on_fetch(adapter):
        state["calls"] += 1
        if state["calls"] == 1:
            raise RuntimeError("throttled by upstream")

    adapter = FakeAdapter(pages=[[_item(uid())]], on_fetch=on_fetch)
    service = ImportService(
        retry_delay_seconds=0.0,
        error_classifier=lambda exc: (
            ImportErrorKind.TRANSIENT if "throttled" in str(exc) else ImportErrorKind.PERMANENT
        ),
    )
    service.register_adapter(adapter)
    job = service.create_job("fake")

    job = service.run(job.id, sink=InMemorySink())

    assert job.status == ImportJobStatus.COMPLETED
    assert job.retries == 1


# --- cancellation, pause and partial semantics ----------------------------------


def test_cancel_during_run_stops_processing():
    adapter = FakeAdapter(pages=[[_item(uid()), _item(uid())], [_item(uid())]])
    service = _make_service(adapter)
    job = service.create_job("fake")

    def on_fetch(fake):
        if len(fake.fetched) == 2:
            service.cancel(job.id)

    adapter.on_fetch = on_fetch

    job = service.run(job.id, sink=InMemorySink())

    assert job.status == ImportJobStatus.CANCELLED
    assert job.items_imported == 2  # first page only
    assert job.finished_at is not None


def test_cancel_after_terminal_state_raises():
    adapter = FakeAdapter(pages=[[_item(uid())]])
    service = _make_service(adapter)
    job = service.create_job("fake")
    service.run(job.id, sink=InMemorySink())

    with pytest.raises(InvalidImportStateError):
        service.cancel(job.id)


def test_run_after_cancel_raises():
    adapter = FakeAdapter(pages=[[_item(uid())]])
    service = _make_service(adapter)
    job = service.create_job("fake")
    service.cancel(job.id)

    with pytest.raises(InvalidImportStateError):
        service.run(job.id, sink=InMemorySink())


def test_partial_when_some_items_fail():
    class BrokenNormalize(FakeAdapter):
        def normalize(self, raw):
            if raw.get("broken"):
                raise PermanentImportError("schema mismatch")
            return super().normalize(raw)

    pages = [[_item(uid()), _item(uid(), broken=True), _item(uid())]]
    service = _make_service(BrokenNormalize(pages))
    job = service.create_job("fake")

    job = service.run(job.id, sink=InMemorySink())

    assert job.status == ImportJobStatus.PARTIAL
    assert job.items_imported == 2
    assert job.items_failed == 1
    assert job.errors[0].kind == ImportErrorKind.PERMANENT
    assert job.errors[0].stage == "normalize"
    assert job.finished_at is not None


def test_pause_mid_page_reruns_the_page_on_resume():
    adapter = FakeAdapter(pages=[[_item(uid()), _item(uid()), _item(uid())], [_item(uid())]])
    service = _make_service(adapter)
    job = service.create_job("fake")
    sink = _PauseAfterFirstItemSink(service, job.id)

    job = service.run(job.id, sink=sink)

    assert job.status == ImportJobStatus.PAUSED
    assert job.checkpoint.page == 1  # the interrupted page will be re-fetched
    assert job.items_imported == 1

    job = service.run(job.id, sink=sink)

    # Page 1 was fetched again; its already-imported items count as existing.
    assert [cursor.page for cursor in adapter.fetched] == [1, 1, 2]
    assert job.status == ImportJobStatus.COMPLETED
    assert job.items_imported == 4
    assert job.items_existing == 1


def test_pause_and_cancel_from_queued_and_paused_states():
    adapter = FakeAdapter(pages=[[_item(uid())], [_item(uid())]])
    service = _make_service(adapter)

    queued = service.create_job("fake")
    assert service.pause(queued.id).status == ImportJobStatus.PAUSED

    paused_job = service.create_job("fake")
    service.run(paused_job.id, sink=InMemorySink(), page_limit=1)
    assert service.cancel(paused_job.id).status == ImportJobStatus.CANCELLED

    with pytest.raises(InvalidImportStateError):
        service.run(paused_job.id, sink=InMemorySink())


def test_page_budget_guard_fails_on_pagination_loop():
    class LoopingAdapter(FakeAdapter):
        def enumerate_pages(self, cursor):
            self.fetched.append(cursor.model_copy())
            return ImportPage(records=[], next_cursor=PageCursor(page=cursor.page + 1, page_size=cursor.page_size))

    service = _make_service(LoopingAdapter(pages=[]))
    job = service.create_job("fake", max_pages=3)

    job = service.run(job.id, sink=InMemorySink())

    assert job.status == ImportJobStatus.FAILED
    assert job.pages_fetched == 3
    assert "page" in job.errors[0].message.lower()


# --- service registry errors ----------------------------------------------------


def test_create_job_with_unknown_source_raises():
    service = ImportService(retry_delay_seconds=0.0)
    with pytest.raises(UnknownImportSourceError):
        service.create_job("bgg")


def test_unknown_job_raises():
    service = ImportService(retry_delay_seconds=0.0)
    with pytest.raises(UnknownImportJobError):
        service.get_job(uid("nope"))


# --- API endpoints ---------------------------------------------------------------


def test_api_adapters_endpoint_lists_registered_stubs():
    client = _make_api_client()
    response = client.get("/imports/adapters")
    assert response.status_code == 200
    by_source = {adapter["source"]: adapter for adapter in response.json()}
    assert set(by_source) == {"steam", "tmdb", "mangadex"}
    assert by_source["steam"]["status"] == "available"
    assert by_source["mangadex"]["status"] == "available"
    assert by_source["tmdb"]["status"] in ("not_configured", "available")


def test_api_create_list_get_job():
    client = _make_api_client()
    response = client.post(
        "/imports",
        json={"source": "tmdb", "page_size": 10, "max_items": 20},
    )
    assert response.status_code == 201, response.text
    job = response.json()
    assert job["source"] == "tmdb"
    assert job["status"] == "queued"
    assert job["scope"] == "popular"
    assert job["checkpoint"]["page"] == 1

    detail = client.get(f"/imports/{job['id']}")
    assert detail.status_code == 200
    assert detail.json()["id"] == job["id"]

    listing = client.get("/imports")
    assert listing.status_code == 200
    assert listing.json()["total"] >= 1


def test_api_create_unknown_source_is_422():
    client = _make_api_client()
    response = client.post("/imports", json={"source": "bgg"})
    assert response.status_code == 422


def test_api_run_unconfigured_adapter_is_501():
    svc = ImportService(retry_delay_seconds=0.0)
    svc.register_adapter(RawgAdapter(api_key=None))
    client = _make_api_client(svc)
    job = client.post("/imports", json={"source": "rawg", "max_items": 5}).json()
    response = client.post(f"/imports/{job['id']}/run")
    assert response.status_code == 501
    assert "rawg" in response.json()["detail"]


def test_api_run_unknown_job_is_404():
    client = _make_api_client()
    response = client.post(f"/imports/{uid('job')}/run")
    assert response.status_code == 404


def test_api_run_with_fake_adapter_persists_items():
    external_id = uid("api")
    service = _make_service(FakeAdapter(pages=[[_item(external_id)]]))
    client = _make_api_client(service)

    job = client.post("/imports", json={"source": "fake"}).json()
    response = client.post(f"/imports/{job['id']}/run", json={})

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "completed"
    assert body["items_imported"] == 1

    with SessionLocal() as db:
        stored = db.scalar(
            select(MediaItem).where(
                MediaItem.external_source == "fake",
                MediaItem.external_id == external_id,
            )
        )
        assert stored is not None


def test_api_pause_run_resume_lifecycle():
    adapter = FakeAdapter(pages=[[_item(uid())], [_item(uid())], [_item(uid())]])
    service = _make_service(adapter)
    client = _make_api_client(service)

    job = client.post("/imports", json={"source": "fake"}).json()

    paused = client.post(f"/imports/{job['id']}/pause")
    assert paused.status_code == 200
    assert paused.json()["status"] == "paused"

    first = client.post(f"/imports/{job['id']}/run", json={"page_limit": 1})
    assert first.status_code == 200
    assert first.json()["status"] == "paused"
    assert first.json()["checkpoint"]["page"] == 2

    final = client.post(f"/imports/{job['id']}/run")
    assert final.status_code == 200
    assert final.json()["status"] == "completed"
    assert final.json()["items_imported"] == 3

    # A finished job cannot run again.
    conflict = client.post(f"/imports/{job['id']}/run")
    assert conflict.status_code == 409


def test_api_cancel_and_conflict_on_second_cancel():
    service = _make_service(FakeAdapter(pages=[[_item(uid())]]))
    client = _make_api_client(service)

    job = client.post("/imports", json={"source": "fake"}).json()
    cancelled = client.post(f"/imports/{job['id']}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"

    second = client.post(f"/imports/{job['id']}/cancel")
    assert second.status_code == 409


def test_api_get_unknown_job_is_404():
    client = _make_api_client()
    assert client.get(f"/imports/{uid('job')}").status_code == 404


# --- live adapter normalization, upsert metadata preservation, persistence ----


def test_anilist_adapter_enumerate_and_normalize():
    captured: list[dict] = []

    def fake_transport(query: str, variables: dict) -> dict:
        captured.append(variables)
        return {
            "data": {
                "Page": {
                    "pageInfo": {"currentPage": 1, "hasNextPage": True},
                    "media": [
                        {
                            "id": 21,
                            "format": "TV",
                            "title": {"romaji": "One Piece", "english": "One Piece", "native": "ワンピース"},
                            "synonyms": ["Ван-Пис", "OP"],
                            "description": "<b>Пиратская</b> история.<br>Легенда.",
                            "startDate": {"year": 1999, "month": 10, "day": 20},
                            "coverImage": {"extraLarge": "https://cdn.example/op.jpg"},
                            "bannerImage": "https://cdn.example/op-banner.jpg",
                            "averageScore": 87,
                            "updatedAt": 1700000100,
                        },
                        {
                            "id": 199,
                            "format": "MOVIE",
                            "title": {"romaji": "Sen to Chihiro", "english": "Spirited Away", "native": "千と千尋"},
                            "synonyms": ["Унесённые призраками"],
                            "description": "Фильм Миядзаки.",
                            "startDate": {"year": 2001, "month": 7, "day": 20},
                            "coverImage": {"large": "https://cdn.example/sa.jpg"},
                            "bannerImage": None,
                            "averageScore": 88,
                            "updatedAt": 1700000050,
                        },
                    ],
                }
            }
        }

    adapter = AniListAdapter(transport=fake_transport)
    page = adapter.enumerate_pages(PageCursor(page=1, page_size=20, token="since:1700000000"))
    assert "updatedAtGreater" not in captured[0]
    assert captured[0]["sort"] == ["UPDATED_TIME_DESC", "ID"]
    assert page.next_cursor is not None and page.next_cursor.page == 2

    tv_item = adapter.normalize(page.records[0])
    assert tv_item.effective_category() == CategoryCode.ANIME
    assert tv_item.title_ru == "Ван-Пис"
    assert tv_item.description == "Пиратская история. Легенда."
    assert tv_item.rating == 8.7

    movie_item = adapter.normalize(page.records[1])
    assert movie_item.effective_category() == CategoryCode.ANIMATION
    assert movie_item.source_format == ANIME_MOVIE_SOURCE_FORMAT
    assert movie_item.title_ru == "Унесённые призраками"

    def cutoff_transport(query: str, variables: dict) -> dict:
        return {
            "data": {
                "Page": {
                    "pageInfo": {"currentPage": 2, "hasNextPage": True},
                    "media": [
                        {
                            "id": 201,
                            "format": "TV",
                            "title": {"romaji": "Newer Anime"},
                            "updatedAt": 1700000010,
                        },
                        {
                            "id": 202,
                            "format": "TV",
                            "title": {"romaji": "Older Anime"},
                            "updatedAt": 1699999900,
                        },
                    ],
                }
            }
        }

    cutoff_adapter = AniListAdapter(transport=cutoff_transport)
    cutoff_page = cutoff_adapter.enumerate_pages(
        PageCursor(page=2, page_size=20, token="since:1700000000")
    )
    assert [r["id"] for r in cutoff_page.records] == [201]
    assert cutoff_page.next_cursor is None


def test_rawg_adapter_pc_only_and_excludes_dlc():
    def fake_transport(url: str, params: dict) -> dict:
        return {
            "next": None,
            "results": [
                {
                    "id": 3498,
                    "name": "Grand Theft Auto V",
                    "name_original": "Grand Theft Auto V",
                    "released": "2013-09-17",
                    "background_image": "https://media.rawg.io/gtav.jpg",
                    "metacritic": 96,
                    "parent_platforms": [{"platform": {"slug": "pc"}}, {"platform": {"slug": "playstation"}}],
                    "short_screenshots": [{"image": "https://media.rawg.io/s1.jpg"}],
                    "parents_count": 0,
                },
                {
                    "id": 99999,
                    "name": "Some Game: Season Pass",
                    "parent_platforms": [{"platform": {"slug": "pc"}}],
                    "parents_count": 1,
                },
                {
                    "id": 88888,
                    "name": "Console Exclusive",
                    "parent_platforms": [{"platform": {"slug": "playstation"}}],
                    "parents_count": 0,
                },
            ],
        }

    adapter = RawgAdapter(api_key="test-key", transport=fake_transport)
    page = adapter.enumerate_pages(PageCursor(page=1, page_size=20))
    items = [adapter.normalize(rec) for rec in page.records]
    assert adapter.eligibility(items[0]) is True
    assert items[0].rating == 9.6
    assert len(items[0].screenshots) == 1
    assert adapter.eligibility(items[1]) is False  # DLC
    assert adapter.eligibility(items[2]) is False  # non-PC


def test_tmdb_adapter_routes_movies_series_and_animation():
    def fake_transport(url: str, params: dict, headers: dict) -> dict:
        return {
            "total_pages": 2,
            "results": [
                {
                    "id": 10,
                    "media_type": "movie",
                    "title": "Кот в сапогах",
                    "original_title": "Puss in Boots",
                    "original_language": "en",
                    "genre_ids": [16, 12],
                    "release_date": "2011-10-28",
                    "poster_path": "/puss.jpg",
                    "vote_average": 6.6,
                },
                {
                    "id": 20,
                    "media_type": "movie",
                    "title": "Начало",
                    "original_title": "Inception",
                    "original_language": "en",
                    "genre_ids": [28, 878],
                    "release_date": "2010-07-16",
                    "poster_path": "/inception.jpg",
                    "vote_average": 8.4,
                },
                {
                    "id": 30,
                    "media_type": "tv",
                    "name": "Во все тяжкие",
                    "original_name": "Breaking Bad",
                    "original_language": "en",
                    "genre_ids": [18],
                    "first_air_date": "2008-01-20",
                    "poster_path": "/bb.jpg",
                    "vote_average": 8.9,
                },
            ],
        }

    adapter = TmdbAdapter(access_token="bearer-token", transport=fake_transport)
    page = adapter.enumerate_pages(PageCursor(page=1, page_size=20))
    assert page.next_cursor is not None and page.next_cursor.token == "tv"

    anim = adapter.normalize(page.records[0])
    movie = adapter.normalize(page.records[1])
    series = adapter.normalize(page.records[2])
    assert anim.effective_category() == CategoryCode.ANIMATION
    assert movie.effective_category() == CategoryCode.MOVIE
    assert series.effective_category() == CategoryCode.SERIES
    assert str(anim.image_url) == "https://image.tmdb.org/t/p/w500/puss.jpg"


def test_db_sink_updates_metadata_without_touching_user_library():
    from app.schemas.media import LibraryEntryUpdate
    from app.services.media import update_library

    ext_id = uid("upsert")
    sink = DbImportSink(SessionLocal())
    first = NormalizedItem(
        external_source="fake",
        external_id=ext_id,
        category=CategoryCode.MOVIE,
        title_ru="Старое название",
        description="Старое описание",
        rating=7.0,
    )
    assert sink.persist(first) == "created"

    with SessionLocal() as db:
        stored = db.scalar(
            select(MediaItem).where(
                MediaItem.external_source == "fake",
                MediaItem.external_id == ext_id,
            )
        )
        assert stored is not None
        media_id = stored.id
        update_library(
            db,
            media_id,
            LibraryEntryUpdate(status="watched", is_favorite=True, personal_note="Личная заметка"),
        )

    second = NormalizedItem(
        external_source="fake",
        external_id=ext_id,
        category=CategoryCode.MOVIE,
        title_ru="Новое название",
        description="Новое описание",
        rating=8.5,
    )
    assert sink.persist(second) == "existing"

    with SessionLocal() as db:
        refreshed = db.get(MediaItem, media_id)
        assert refreshed is not None
        assert refreshed.title_ru == "Новое название"
        assert refreshed.description == "Новое описание"
        assert refreshed.rating == 8.5
        assert refreshed.library is not None
        assert refreshed.library.status == "watched"
        assert refreshed.library.is_favorite is True
        assert refreshed.library.personal_note == "Личная заметка"


def test_persistent_import_jobs_cursors_and_history():
    ext_id = uid("persist")
    service = ImportService(retry_delay_seconds=0.0, session_factory=SessionLocal)
    service.register_adapter(FakeAdapter(pages=[[_item(ext_id)]]))

    job = service.create_job("fake", page_size=10, max_items=10)
    finished = service.run(job.id, sink=DbImportSink(SessionLocal()))
    assert finished.status == ImportJobStatus.COMPLETED

    # Re-create service instance against the same DB to verify persistence across restarts.
    restarted = ImportService(retry_delay_seconds=0.0, session_factory=SessionLocal)
    restarted.register_adapter(FakeAdapter(pages=[]))
    loaded = restarted.get_job(job.id)
    assert loaded.id == job.id
    assert loaded.status == ImportJobStatus.COMPLETED
    assert any(c.source == "fake" for c in restarted.list_cursors())
    assert any(h.job_id == job.id for h in restarted.list_history())


def test_steam_adapter_enumerates_and_normalizes_pc_games():
    from app.importers.steam import SteamAdapter

    search_html = """
    <a data-ds-appid="1091500">
        <span class="title">Cyberpunk 2077</span>
        <span class="platform_img win"></span>
        <div class="search_released">9 дек. 2020 г.</div>
        <span class="search_review_summary" data-tooltip-html="Очень положительные&lt;br&gt;85% из 1000"></span>
    </a>
    <a data-ds-appid="2138330">
        <span class="title">Cyberpunk 2077: Phantom Liberty</span>
        <span class="platform_img win"></span>
        <div class="search_released">26 сен. 2023 г.</div>
    </a>
    <a data-ds-appid="100,200">
        <span class="title">Bundle Skipped</span>
    </a>
    """

    def fake_search(params: dict) -> dict:
        assert params["category1"] == 998
        assert params["l"] == "russian"
        return {"success": 1, "total_count": 50, "results_html": search_html}

    def fake_details(appid: str) -> dict:
        if appid == "1091500":
            return {
                "1091500": {
                    "success": True,
                    "data": {
                        "name": "Cyberpunk 2077",
                        "type": "game",
                        "short_description": "<b>RPG</b> в Найт-Сити.",
                        "header_image": "https://cdn.example/cp2077.jpg",
                        "background_raw": "https://cdn.example/cp2077-bg.jpg",
                        "metacritic": {"score": 86},
                        "release_date": {"date": "9 дек. 2020 г."},
                        "screenshots": [{"path_full": "https://cdn.example/s1.jpg"}],
                    },
                }
            }
        return {
            "2138330": {
                "success": True,
                "data": {
                    "name": "Cyberpunk 2077: Phantom Liberty",
                    "type": "dlc",
                },
            }
        }

    adapter = SteamAdapter(search_transport=fake_search, details_transport=fake_details)
    page = adapter.enumerate_pages(PageCursor(page=1, page_size=20))
    assert len(page.records) == 2  # bundle "100,200" skipped
    assert page.next_cursor is not None and page.next_cursor.page == 2

    items = [adapter.normalize(r) for r in page.records]
    assert adapter.eligibility(items[0]) is True
    assert items[0].external_source == "steam"
    assert items[0].external_id == "1091500"
    assert items[0].title_ru == "Cyberpunk 2077"
    assert items[0].description == "RPG в Найт-Сити."
    assert items[0].release_year == 2020
    assert items[0].rating == 8.6
    assert str(items[0].image_url) == "https://cdn.example/cp2077.jpg"
    assert len(items[0].screenshots) == 1

    assert adapter.eligibility(items[1]) is False  # DLC excluded


def test_api_save_tmdb_key_updates_env_and_enables_adapter(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    monkeypatch.setattr(imports_api, "ENV_FILE_PATH", env_file)

    svc = ImportService(retry_delay_seconds=0.0)
    svc.register_adapter(TmdbAdapter(api_key=None, access_token=None))
    client = _make_api_client(svc)

    # First test a v3 API key (short hex string).
    res_v3 = client.post("/imports/tmdb-key", json={"key": "1234567890abcdef1234567890abcdef"})
    assert res_v3.status_code == 200, res_v3.text
    assert res_v3.json()["status"] == "available"
    content = env_file.read_text(encoding="utf-8")
    assert "MEDIAVAULT_TMDB_API_KEY=1234567890abcdef1234567890abcdef" in content

    # Now test a v4 Bearer JWT token.
    jwt_token = "Bearer eyJhbGciOiJIUzI1NiJ9.payload_long_enough_to_be_detected_as_jwt_token_value.sig"
    res_v4 = client.post("/imports/tmdb-key", json={"key": jwt_token})
    assert res_v4.status_code == 200, res_v4.text
    assert res_v4.json()["status"] == "available"
    content2 = env_file.read_text(encoding="utf-8")
    assert "MEDIAVAULT_TMDB_ACCESS_TOKEN=eyJhbGciOiJIUzI1NiJ9." in content2
    assert "MEDIAVAULT_TMDB_API_KEY=\n" in content2


def test_resolve_outbound_proxy_converts_socks5_when_socksio_missing(monkeypatch):
    from app.importers.base import resolve_outbound_proxy

    monkeypatch.setenv("MEDIAVAULT_PROXY_URL", "socks5://127.0.0.1:10808")
    monkeypatch.setattr("importlib.util.find_spec", lambda name: None if name == "socksio" else object())
    # Mock socket.create_connection so test does not depend on Happ running during CI.
    class _DummySock:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    monkeypatch.setattr("socket.create_connection", lambda *args, **kwargs: _DummySock())
    assert resolve_outbound_proxy() == "http://127.0.0.1:10808"

    monkeypatch.setattr("socket.create_connection", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("down")))
    assert resolve_outbound_proxy() is None


def test_steam_browse_item_parses_hashed_assets_screenshots_and_dlc():
    from app.importers.steam import SteamAdapter

    game_detail = SteamAdapter._parse_browse_item(
        {
            "appid": 4705510,
            "name": "Happy Wheels",
            "type": 0,
            "assets": {
                "asset_url_format": "steam/apps/4705510/${FILENAME}?t=1791030748",
                "header": "acd7fedba57cc1d506f18886ae6c937f754da6c1/header.jpg",
                "library_hero": "af6e926f8e3d12c2aaa9ec59fd8d5326c188c8f6/library_hero.jpg",
            },
            "screenshots": {
                "all_ages_screenshots": [
                    {
                        "filename": "steam/apps/4705510/hash2/ss_2.jpg?t=1791030748",
                        "ordinal": 2,
                    },
                ],
                "mature_content_screenshots": [
                    {
                        "filename": "steam/apps/4705510/hash1/ss_1.jpg?t=1791030748",
                        "ordinal": 1,
                    },
                ],
            },
            "release": {"steam_release_date": 1607472000},
            "reviews": {"summary_filtered": {"percent_positive": 95}},
            "basic_info": {"short_description": "Физическая аркада на выживание."},
        }
    )

    assert game_detail["type"] == "game"
    assert game_detail["short_description"] == "Физическая аркада на выживание."
    assert (
        game_detail["header_image"]
        == "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/4705510/acd7fedba57cc1d506f18886ae6c937f754da6c1/header.jpg?t=1791030748"
    )
    assert (
        game_detail["background"]
        == "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/4705510/af6e926f8e3d12c2aaa9ec59fd8d5326c188c8f6/library_hero.jpg?t=1791030748"
    )
    assert game_detail["screenshots"] == [
        {
            "path_full": "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/4705510/hash1/ss_1.jpg?t=1791030748"
        },
        {
            "path_full": "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/4705510/hash2/ss_2.jpg?t=1791030748"
        },
    ]
    assert game_detail["release_date"] == {"date": "2020-12-09"}
    assert game_detail["review_rating"] == 9.5

    dlc_detail = SteamAdapter._parse_browse_item({"appid": 2138330, "name": "Phantom Liberty", "type": 4})
    assert dlc_detail["type"] == "dlc"


def test_adapters_search_external_and_api_search_add_item():
    from app.importers.steam import SteamAdapter

    ext_game_id = uid("2920")

    def fake_steam_search(params: dict) -> dict:
        assert params["term"] == "Witcher"
        return {
            "success": 1,
            "total_count": 1,
            "results_html": (
                f'<a data-ds-appid="{ext_game_id}"><span class="title">The Witcher 3</span>'
                '<span class="platform_img win"></span></a>'
            )
            if ext_game_id.isdigit()
            else '<a data-ds-appid="292030"><span class="title">The Witcher 3</span><span class="platform_img win"></span></a>',
        }

    def fake_steam_details(appid: str) -> dict:
        return {
            appid: {
                "success": True,
                "data": {
                    "name": "Ведьмак 3: Дикая Охота",
                    "type": "game",
                    "short_description": "Ролевая игра.",
                    "header_image": "https://cdn.example/w3.jpg",
                    "release_date": {"date": "2015-05-18"},
                    "screenshots": [{"path_full": "https://cdn.example/w3-ss.jpg"}],
                },
            }
        }

    steam = SteamAdapter(search_transport=fake_steam_search, details_transport=fake_steam_details)
    steam_results = steam.search_external("Witcher", limit=5)
    assert len(steam_results) == 1
    assert steam_results[0].external_id == "292030"
    assert steam_results[0].title_ru == "Ведьмак 3: Дикая Охота"
    assert steam_results[0].release_year == 2015

    # Test TMDB search_external (multi search + URL lookup).
    def fake_tmdb_transport(url: str, params: dict, headers: dict) -> dict:
        if url.endswith("/movie/550"):
            return {
                "id": 550,
                "title": "Бойцовский клуб",
                "original_title": "Fight Club",
                "release_date": "1999-10-15",
                "vote_average": 8.4,
            }
        return {
            "results": [
                {"id": 1, "media_type": "person", "name": "Brad Pitt"},
                {
                    "id": 550,
                    "media_type": "movie",
                    "title": "Бойцовский клуб",
                    "original_title": "Fight Club",
                    "release_date": "1999-10-15",
                    "vote_average": 8.4,
                },
            ]
        }

    tmdb = TmdbAdapter(api_key="test-key", transport=fake_tmdb_transport)
    assert len(tmdb.search_external("Fight Club")) == 1
    assert tmdb.search_external("https://www.themoviedb.org/movie/550-fight-club")[0].external_id == "movie:550"

    # Test AniList search_external.
    def fake_anilist_transport(query: str, variables: dict) -> dict:
        assert variables["search"] == "Bebop"
        return {
            "data": {
                "Page": {
                    "media": [
                        {
                            "id": 1,
                            "format": "TV",
                            "title": {"romaji": "Cowboy Bebop", "english": "Cowboy Bebop"},
                            "synonyms": ["Ковбой Бибоп"],
                            "averageScore": 86,
                            "startDate": {"year": 1998, "month": 4, "day": 3},
                        }
                    ]
                }
            }
        }

    anilist = AniListAdapter(transport=fake_anilist_transport)
    ani_results = anilist.search_external("Bebop")
    assert len(ani_results) == 1
    assert ani_results[0].title_ru == "Ковбой Бибоп"

    # Test /imports/search and /imports/add-item API endpoints using a unique external ID.
    unique_id = uid("manual")

    class _ManualFakeAdapter(ImportAdapter):
        source = "manual_fake"

        def health(self):
            from app.importers.base import AdapterHealth

            return AdapterHealth(source=self.source, status=AdapterHealthStatus.AVAILABLE)

        def enumerate_pages(self, cursor: PageCursor) -> ImportPage:
            return ImportPage(records=[], next_cursor=None)

        def normalize(self, raw: dict) -> NormalizedItem:
            return NormalizedItem(**raw)

        def search_external(self, query: str, *, limit: int = 10) -> list[NormalizedItem]:
            return [
                NormalizedItem(
                    external_source=self.source,
                    external_id=unique_id,
                    category=CategoryCode.ANIME,
                    source_format=ANIME_MOVIE_SOURCE_FORMAT,
                    title_ru=f"Найденный {query}",
                    release_year=2024,
                    rating=8.9,
                )
            ]

    svc = ImportService(retry_delay_seconds=0.0)
    svc.register_adapter(_ManualFakeAdapter())
    client = _make_api_client(svc)

    res_before = client.get("/imports/search", params={"source": "manual_fake", "q": "Тайтл"})
    assert res_before.status_code == 200, res_before.text
    items_before = res_before.json()["items"]
    assert len(items_before) == 1
    assert items_before[0]["category"] == "animation"  # anime_movie -> animation
    assert items_before[0]["existing_media_id"] is None

    payload = {k: v for k, v in items_before[0].items() if k != "existing_media_id"}
    added = client.post("/imports/add-item", json=payload)
    assert added.status_code == 200, added.text
    added_id = added.json()["id"]
    assert added.json()["category"] == "animation"

    res_after = client.get("/imports/search", params={"source": "manual_fake", "q": "Тайтл"})
    assert res_after.status_code == 200
    assert res_after.json()["items"][0]["existing_media_id"] == added_id


def test_tmdb_enumerate_pages_per_category(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_get(self, path: str, params: dict) -> dict:
        calls.append((path, dict(params)))
        if path == "/discover/tv" and params.get("with_genres") is None:
            return {
                "total_pages": 5,
                "results": [
                    {"id": 1, "name": "Anime", "genre_ids": [16], "origin_country": ["JP"]},
                    {"id": 2, "name": "J-Drama", "genre_ids": [18], "origin_country": ["JP"]},
                    {"id": 3, "name": "Western Cartoon", "genre_ids": [16], "origin_country": ["US"]},
                ],
            }
        return {"total_pages": 5, "results": [{"id": 10, "title": "Sample", "genre_ids": [16]}]}

    adapter = TmdbAdapter(access_token="tok")
    monkeypatch.setattr(TmdbAdapter, "_get", fake_get)

    page_movie = adapter.enumerate_pages(PageCursor(page=1, page_size=20, token="cat:movie"))
    assert calls[-1][0] == "/discover/movie"
    assert calls[-1][1].get("without_genres") == "16"
    assert page_movie.next_cursor is not None
    assert page_movie.next_cursor.token == "cat:movie"
    assert page_movie.next_cursor.page == 2

    page_anim = adapter.enumerate_pages(PageCursor(page=1, page_size=20, token="cat:animation"))
    assert calls[-1][0] == "/discover/movie"
    assert calls[-1][1].get("with_genres") == "16"
    assert page_anim.next_cursor is not None
    assert page_anim.next_cursor.token == "cat:animation:tv"
    assert page_anim.next_cursor.page == 1

    page_anim_tv = adapter.enumerate_pages(page_anim.next_cursor)
    assert calls[-1][0] == "/discover/tv"
    assert calls[-1][1].get("with_genres") == "16"
    assert calls[-1][1].get("with_origin_country") == "JP"
    assert page_anim_tv.next_cursor is not None
    assert page_anim_tv.next_cursor.token == "cat:animation:movie"
    assert page_anim_tv.next_cursor.page == 2

    normalized_tv_anime = adapter.normalize(
        {"id": 999, "media_type": "tv", "name": "Тест Аниме", "genre_ids": [16], "origin_country": ["JP"]}
    )
    assert normalized_tv_anime.category == CategoryCode.ANIMATION
    assert normalized_tv_anime.source_format == "anime_tv"

    page_anime = adapter.enumerate_pages(PageCursor(page=1, page_size=20, token="cat:anime"))
    assert calls[-1][0] == "/discover/tv"
    assert calls[-1][1].get("with_genres") == "16"
    assert calls[-1][1].get("with_origin_country") == "JP"
    assert page_anime.next_cursor is not None
    assert page_anime.next_cursor.token == "cat:anime"

    page_series = adapter.enumerate_pages(PageCursor(page=1, page_size=20, token="cat:series"))
    assert calls[-1][0] == "/discover/tv"
    assert [r["id"] for r in page_series.records] == [2, 3]
    assert page_series.next_cursor is not None
    assert page_series.next_cursor.token == "cat:series"


def test_import_service_per_category_sync_cursor():
    seen_tokens: list[str | None] = []
    source_name = uid("tmdb_cat")

    class _CatFakeAdapter:
        source = source_name

        def health(self) -> AdapterHealth:
            return AdapterHealth(source=self.source, status=AdapterHealthStatus.AVAILABLE)

        def enumerate_pages(self, cursor: PageCursor) -> ImportPage:
            seen_tokens.append(cursor.token)
            return ImportPage(
                records=[_item(uid("it"), category="anime")],
                next_cursor=None,
            )

        def normalize(self, raw: dict) -> NormalizedItem:
            return NormalizedItem(external_source=self.source, **{k: v for k, v in raw.items() if k != "external_source"})

    svc = ImportService(session_factory=SessionLocal, retry_delay_seconds=0.0)
    svc.register_adapter(_CatFakeAdapter())

    job = svc.create_incremental_sync_job(
        source_name,
        category=CategoryCode.ANIME,
        page_size=20,
        max_items=20,
        max_pages=1,
    )
    assert job.checkpoint.token == "cat:anime"
    with SessionLocal() as db:
        job = svc.run(job.id, sink=DbImportSink(db))
    assert job.status == ImportJobStatus.COMPLETED
    assert seen_tokens == ["cat:anime"]

    cursors = {c.source: c for c in svc.list_cursors()}
    cursor = cursors.get(f"{source_name}:anime")
    assert cursor is not None
    assert cursor.cursor_token == "cat:anime"


def test_search_ignores_punctuation_and_matches_alt_titles():
    from app.schemas.media import MediaItemCreate
    from app.services.media import list_media, upsert_imported_media

    eid1 = uid("kny1")
    eid2 = uid("kny2")
    with SessionLocal() as db:
        upsert_imported_media(
            db,
            MediaItemCreate(
                category=CategoryCode.ANIMATION,
                title_ru="Клинок, рассекающий демонов: Поезд",
                external_source="test",
                external_id=eid1,
            ),
        )
        upsert_imported_media(
            db,
            MediaItemCreate(
                category=CategoryCode.ANIMATION,
                title_ru="Истребитель демонов",
                alt_titles="Клинок, рассекающий демонов | Demon Slayer",
                external_source="test",
                external_id=eid2,
            ),
        )
        items, total = list_media(db, q="Клинок рассекающий демонов", page_size=50)
        found_ids = {it.external_id for it in items}
        assert eid1 in found_ids
        assert eid2 in found_ids
        assert total >= 2


def test_list_media_excludes_not_wanted_by_default():
    from app.database.models import LibraryStatus
    from app.schemas.media import LibraryEntryUpdate, MediaItemCreate
    from app.services.media import list_media, update_library, upsert_imported_media

    eid = uid("nw")
    with SessionLocal() as db:
        item, _ = upsert_imported_media(
            db,
            MediaItemCreate(
                category=CategoryCode.MOVIE,
                title_ru=f"Скрытый фильм {eid}",
                external_source="test",
                external_id=eid,
            ),
        )
        update_library(db, item.id, LibraryEntryUpdate(status=LibraryStatus.NOT_WANTED))

        items_default, _ = list_media(db, q=eid)
        assert all(it.external_id != eid for it in items_default)

        items_archive, _ = list_media(db, q=eid, status="not_wanted")
        assert [it.external_id for it in items_archive] == [eid]

        items_all, _ = list_media(db, q=eid, include_archived=True)
        assert [it.external_id for it in items_all] == [eid]


def test_user_rating_defaults_to_5_and_updates():
    from app.database.models import LibraryStatus
    from app.schemas.media import LibraryEntryUpdate, MediaItemCreate
    from app.services.media import update_library, upsert_imported_media

    eid = uid("rate")
    with SessionLocal() as db:
        item, _ = upsert_imported_media(
            db,
            MediaItemCreate(
                category=CategoryCode.GAME,
                title_ru=f"Игра с оценкой {eid}",
                external_source="test",
                external_id=eid,
            ),
        )
        lib1 = update_library(db, item.id, LibraryEntryUpdate(status=LibraryStatus.PLAYED))
        assert lib1.status == "played"
        assert lib1.user_rating == 5

        lib2 = update_library(db, item.id, LibraryEntryUpdate(user_rating=9))
        assert lib2.user_rating == 9

        lib3 = update_library(db, item.id, LibraryEntryUpdate(status=LibraryStatus.WANT_TO_PLAY))
        assert lib3.status == "want_to_play"
        assert lib3.user_rating is None


def test_recommendations_exclude_marked_items(monkeypatch):
    from app.database.models import LibraryStatus
    from app.schemas.media import LibraryEntryUpdate, MediaItemCreate
    from app.schemas.recommendations import RecommendationRequest
    from app.services import recommendations as rec_service
    from app.services.media import update_library, upsert_imported_media

    eid_played = uid("rec_p")
    eid_want = uid("rec_w")
    title_played = f"Пройденная игра {eid_played}"
    title_want = f"Желаемая игра {eid_want}"
    title_fresh = f"Новая рекомендация {uid('fresh')}"

    with SessionLocal() as db:
        it_p, _ = upsert_imported_media(
            db,
            MediaItemCreate(
                category=CategoryCode.GAME,
                title_ru=title_played,
                external_source="test",
                external_id=eid_played,
            ),
        )
        update_library(db, it_p.id, LibraryEntryUpdate(status=LibraryStatus.PLAYED, user_rating=10))

        it_w, _ = upsert_imported_media(
            db,
            MediaItemCreate(
                category=CategoryCode.GAME,
                title_ru=title_want,
                external_source="test",
                external_id=eid_want,
            ),
        )
        update_library(db, it_w.id, LibraryEntryUpdate(status=LibraryStatus.WANT_TO_PLAY))

        def fake_llm(prompt: str):
            assert title_played in prompt
            assert title_want in prompt
            assert "Excluded By Button" in prompt
            assert "10/10" not in prompt
            assert "Персональный ИИ-рекомендатель" in prompt
            assert "5 надёжных попаданий + 5 неожиданных" in prompt
            return (
                "xai/grok-4.6",
                [
                    {"title_ru": title_played, "title_original": title_played, "release_year": 2024, "kind": "hit", "reason": "Already played"},
                    {"title_ru": title_want, "title_original": title_want, "release_year": 2024, "kind": "hit", "reason": "Already wanted"},
                    {"title_ru": "Excluded By Button", "title_original": "Excluded By Button", "release_year": 2024, "kind": "unexpected", "reason": "Excluded"},
                    {"title_ru": title_fresh, "title_original": title_fresh, "release_year": 2025, "kind": "hit", "reason": "Отлично подходит"},
                ],
            )

        monkeypatch.setattr(rec_service, "_call_llm", fake_llm)
        monkeypatch.setattr(rec_service.SteamAdapter, "search_external", lambda self, q, limit=2: [])

        resp = rec_service.generate_recommendations(
            db,
            RecommendationRequest(
                target_type="game",
                count=10,
                exclude_titles=["Excluded By Button"],
            ),
        )
        returned_titles = [x.title_ru for x in resp.items]
        assert title_played not in returned_titles
        assert title_want not in returned_titles
        assert "Excluded By Button" not in returned_titles
        assert returned_titles == [title_fresh]


def test_mangadex_adapter_enumerate_normalize_and_search():
    from app.importers.mangadex import MANGADEX_API_BASE_URL, MangaDexAdapter

    assert MANGADEX_API_BASE_URL == "https://api.mangadex.org"

    manga_uuid = "801513ba-a712-498c-8f57-cae55b38cc92"
    manhwa_uuid = "32d76d19-8a05-4db0-9fc2-e0b0648fe9d0"
    comic_uuid = "11111111-2222-3333-4444-555555555555"

    calls: list[tuple[str, dict]] = []

    def fake_transport(path: str, params: dict) -> dict:
        calls.append((path, dict(params)))
        if path == f"/manga/{manga_uuid}":
            return {
                "result": "ok",
                "data": {
                    "id": manga_uuid,
                    "type": "manga",
                    "attributes": {
                        "title": {"en": "Berserk"},
                        "altTitles": [{"ru": "Берсерк"}, {"ja": "ベルセルク"}],
                        "description": {"ru": "[Сюжет](https://example.com) о **Гатсе**."},
                        "originalLanguage": "ja",
                        "status": "ongoing",
                        "year": 1989,
                        "tags": [],
                        "updatedAt": "2026-11-20T10:00:00+00:00",
                    },
                    "relationships": [
                        {"type": "cover_art", "attributes": {"fileName": "berserk.jpg"}}
                    ],
                },
            }
        if path == "/statistics/manga":
            return {
                "result": "ok",
                "statistics": {
                    manga_uuid: {"rating": {"bayesian": 9.46}},
                    manhwa_uuid: {"rating": {"average": 8.64}},
                },
            }
        return {
            "result": "ok",
            "total": 50,
            "data": [
                {
                    "id": manga_uuid,
                    "type": "manga",
                    "attributes": {
                        "title": {"en": "Berserk"},
                        "altTitles": [{"ru": "Берсерк"}, {"ja": "ベルセルク"}],
                        "description": {"ru": "История Чёрного Мечника."},
                        "originalLanguage": "ja",
                        "status": "ongoing",
                        "year": 1989,
                        "tags": [],
                        "updatedAt": "2026-11-20T10:00:00+00:00",
                    },
                    "relationships": [
                        {"type": "cover_art", "attributes": {"fileName": "berserk.jpg"}}
                    ],
                },
                {
                    "id": manhwa_uuid,
                    "type": "manga",
                    "attributes": {
                        "title": {"en": "Solo Leveling"},
                        "altTitles": [{"ru": "Поднятие уровня в одиночку"}, {"ko": "나 혼자만 레벨업"}],
                        "description": {"en": "Hunter Jinwoo story."},
                        "originalLanguage": "ko",
                        "status": "completed",
                        "year": 2018,
                        "tags": [{"attributes": {"name": {"en": "Long Strip"}}}],
                        "updatedAt": "2026-11-19T10:00:00+00:00",
                    },
                    "relationships": [
                        {"type": "cover_art", "attributes": {"fileName": "solo.png"}}
                    ],
                },
                {
                    "id": comic_uuid,
                    "type": "manga",
                    "attributes": {
                        "title": {"en": "Web Comic Sample"},
                        "altTitles": [],
                        "description": {"en": "Indie comic."},
                        "originalLanguage": "en",
                        "year": 2022,
                        "tags": [{"attributes": {"name": {"en": "Web Comic"}}}],
                        "updatedAt": "2026-11-10T10:00:00+00:00",
                    },
                    "relationships": [],
                },
            ],
        }

    adapter = MangaDexAdapter(transport=fake_transport)
    assert adapter.health().status == AdapterHealthStatus.AVAILABLE

    page = adapter.enumerate_pages(PageCursor(page=1, page_size=20))
    assert len(page.records) == 3
    assert page.next_cursor is not None and page.next_cursor.page == 2
    assert calls[0][1]["order[followedCount]"] == "desc"

    items = [adapter.normalize(rec) for rec in page.records]
    assert items[0].category == CategoryCode.MANGA
    assert items[0].title_ru == "Берсерк"
    assert items[0].title_original == "ベルセルク"
    assert items[0].title_en == "Berserk"
    assert items[0].source_format == "manga"
    assert items[0].publication_status == "ongoing"
    assert items[0].rating == 9.5
    assert str(items[0].image_url) == f"https://uploads.mangadex.org/covers/{manga_uuid}/berserk.jpg.512.jpg"

    assert items[1].title_ru == "Поднятие уровня в одиночку"
    assert items[1].title_original == "나 혼자만 레벨업"
    assert items[1].source_format == "manhwa"
    assert items[1].publication_status == "completed"
    assert items[1].rating == 8.6

    assert items[2].source_format == "web_comic"

    # Incremental sync with since:<ts> filters older entries and stops pagination.
    since_ts = 1794800000  # between 2026-11-10 and 2026-11-19
    inc_page = adapter.enumerate_pages(PageCursor(page=1, page_size=20, token=f"since:{since_ts}"))
    assert [r["id"] for r in inc_page.records] == [manga_uuid, manhwa_uuid]
    assert inc_page.next_cursor is None

    # URL lookup
    direct = adapter.search_external(f"https://mangadex.org/title/{manga_uuid}/berserk")
    assert len(direct) == 1
    assert direct[0].external_id == manga_uuid
    assert direct[0].description == "Сюжет о Гатсе."

    # Text search
    text_hits = adapter.search_external("Berserk", limit=3)
    assert len(text_hits) == 3


def test_manga_recommendations_use_mangadex_enrichment(monkeypatch):
    from app.database.models import LibraryStatus
    from app.schemas.media import LibraryEntryUpdate, MediaItemCreate
    from app.schemas.recommendations import RecommendationRequest
    from app.services import recommendations as rec_service
    from app.services.media import update_library, upsert_imported_media

    eid_read = uid("rec_m")
    title_read = f"Прочитанная манга {eid_read}"
    title_fresh = f"Новая манга {uid('fresh_m')}"

    with SessionLocal() as db:
        it_r, _ = upsert_imported_media(
            db,
            MediaItemCreate(
                category=CategoryCode.MANGA,
                title_ru=title_read,
                external_source="mangadex",
                external_id=eid_read,
            ),
        )
        update_library(db, it_r.id, LibraryEntryUpdate(status=LibraryStatus.READ, user_rating=9))

        def fake_llm(prompt: str):
            assert title_read in prompt
            assert '"rating": 9' in prompt
            assert "мангу, манхву, маньхуа или комиксы" in prompt
            return (
                "gpt-4o-mini",
                [
                    {"title_ru": title_read, "title_original": title_read, "release_year": 2020, "kind": "hit", "reason": "Dup"},
                    {"title_ru": title_fresh, "title_original": "Fresh Manga", "release_year": 2023, "kind": "unexpected", "reason": "Отличная манга"},
                ],
            )

        monkeypatch.setattr(rec_service, "_call_llm", fake_llm)
        monkeypatch.setattr(
            rec_service.MangaDexAdapter,
            "search_external",
            lambda self, q, limit=2: [
                NormalizedItem(
                    external_source="mangadex",
                    external_id=uid("md"),
                    category=CategoryCode.MANGA,
                    title_ru=title_fresh,
                    title_original="Fresh Manga",
                    release_year=2023,
                    rating=8.8,
                    source_format="manhwa",
                )
            ],
        )

        resp = rec_service.generate_recommendations(
            db,
            RecommendationRequest(target_type="manga", count=5),
        )
        assert [x.title_ru for x in resp.items] == [title_fresh]
        assert resp.items[0].category == CategoryCode.MANGA
        assert resp.items[0].source_format == "manhwa"
        assert resp.items[0].rating == 8.8


def test_mangadex_backfill_publication_statuses():
    from app.importers.mangadex import MangaDexAdapter
    from app.schemas.media import MediaItemCreate
    from app.services.media import upsert_imported_media

    target_uuid = str(uuid.uuid4())
    with SessionLocal() as db:
        item, _ = upsert_imported_media(
            db,
            MediaItemCreate(
                category=CategoryCode.MANGA,
                title_ru=f"Без статуса {target_uuid[:8]}",
                external_source="mangadex",
                external_id=target_uuid,
                publication_status=None,
            ),
        )
        assert item.publication_status is None

    def fake_transport(path: str, params: dict) -> dict:
        assert path == "/manga"
        assert target_uuid in params["ids[]"]
        return {
            "result": "ok",
            "data": [
                {
                    "id": target_uuid,
                    "type": "manga",
                    "attributes": {"status": "completed"},
                }
            ],
        }

    svc = ImportService(retry_delay_seconds=0.0, session_factory=SessionLocal)
    svc.register_adapter(MangaDexAdapter(transport=fake_transport))
    client = _make_api_client(svc)

    res = client.post("/imports/mangadex-backfill-status")
    assert res.status_code == 200, res.text
    assert res.json()["updated"] >= 1

    with SessionLocal() as db:
        refreshed = db.scalar(
            select(MediaItem).where(
                MediaItem.external_source == "mangadex",
                MediaItem.external_id == target_uuid,
            )
        )
        assert refreshed is not None
        assert refreshed.publication_status == "completed"


def test_recommendations_balance_hits_unexpected_and_custom_wish(monkeypatch):
    from app.database.models import LibraryStatus
    from app.schemas.media import LibraryEntryUpdate, MediaItemCreate
    from app.schemas.recommendations import RecommendationRequest
    from app.services import recommendations as rec_service
    from app.services.media import update_library, upsert_imported_media

    with SessionLocal() as db:
        rated_title = f"Оценённая игра {uid('rated')}"
        item, _ = upsert_imported_media(
            db,
            MediaItemCreate(
                category=CategoryCode.GAME,
                title_ru=rated_title,
                external_source="test",
                external_id=uid("rated"),
            ),
        )
        update_library(
            db,
            item.id,
            LibraryEntryUpdate(
                status=LibraryStatus.PLAYED,
                user_rating=10,
                is_favorite=True,
                personal_note="Отличный детективный сюжет и атмосфера",
            ),
        )

        # LLM returns 7 hits then 7 unexpected; backend must pick 5 hits + 5 unexpected
        candidates = [
            {
                "title_ru": f"Попадание {i} {uid('h')}",
                "title_original": f"Hit {i}",
                "release_year": 2020 + i,
                "kind": "hit",
                "genres": "cRPG, Детектив",
                "summary": f"Краткая завязка {i}",
                "reason": f"Точное попадание {i}",
                "risks": None if i % 2 == 0 else "Много текста",
                "completion_status": "Завершена",
                "audience_rating": "Steam 95%",
            }
            for i in range(1, 8)
        ] + [
            {
                "title_ru": f"Неожиданное {i} {uid('u')}",
                "title_original": f"Unexpected {i}",
                "release_year": 2015 + i,
                "kind": "unexpected",
                "genres": "Комедия, Абсурд",
                "summary": f"Безумная завязка {i}",
                "reason": f"Неожиданный выбор {i}",
                "risks": "Странный юмор",
                "completion_status": "Завершена",
                "audience_rating": "Steam 88%",
            }
            for i in range(1, 8)
        ]

        captured: dict[str, str] = {}

        def fake_llm(prompt: str):
            captured["prompt"] = prompt
            return ("gpt-4o-mini", candidates)

        monkeypatch.setattr(rec_service, "_call_llm", fake_llm)
        monkeypatch.setattr(rec_service.SteamAdapter, "search_external", lambda self, q, limit=2: [])

        resp = rec_service.generate_recommendations(
            db,
            RecommendationRequest(
                target_type="game",
                count=10,
                custom_wish="Хочу комедийный детектив без гринда",
                exclude_titles=["Session Skip 1"],
            ),
        )

        prompt = captured["prompt"]
        assert "Оценённая игра" in prompt  # included in JSON taste profile and exclusion list
        assert '"rated_titles"' in prompt
        assert '"rating": 10' in prompt
        assert '"favorite": true' in prompt
        assert "Отличный детективный сюжет и атмосфера" in prompt
        assert "Хочу комедийный детектив без гринда" in prompt
        assert "Session Skip 1" in prompt
        assert "Pantheon" not in prompt  # no hardcoded personal preferences in open-source prompt

        assert len(resp.items) == 10
        hits = [it for it in resp.items if it.recommendation_kind == "hit"]
        unexpected = [it for it in resp.items if it.recommendation_kind == "unexpected"]
        assert len(hits) == 5
        assert len(unexpected) == 5
        assert hits[0].genres == "cRPG, Детектив"
        assert hits[0].description == "Краткая завязка 1"
        assert hits[0].risks == "Много текста"
        assert hits[0].completion_info == "Завершена"
        assert hits[0].audience_rating_text == "Steam 95%"





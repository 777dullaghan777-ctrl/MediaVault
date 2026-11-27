"""Tests for centralized AI settings, appearance/experience settings, and simplified imports."""

from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import imports as imports_api
from app.config import settings as app_settings_obj
from app.database.models import AppSettingRecord
from app.database.session import SessionLocal
from app.importers.base import (
    AdapterHealth,
    AdapterHealthStatus,
    ImportAdapter,
    ImportPage,
    NormalizedItem,
    PageCursor,
)
from app.services import ai_client
from app.services.import_service import ImportService


def test_settings_get_defaults_and_patch_persistence(client, tmp_path, monkeypatch):
    temp_env = tmp_path / ".env"
    monkeypatch.setattr(ai_client, "ENV_FILE_PATH", temp_env)
    monkeypatch.delenv("MEDIAVAULT_AI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(app_settings_obj, "ai_api_key", None)

    resp = client.get("/api/v1/settings")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body) == {"ai", "appearance", "experience"}
    assert body["appearance"]["preset"] == "midnight"
    assert body["experience"]["default_view"] == "grid"
    assert body["experience"]["default_page_size"] == 20

    patch_payload = {
        "appearance": {
            "preset": "custom",
            "custom_colors": {
                "bg": "#11121a",
                "surface": "#191b26",
                "surface2": "#242736",
                "accent": "#ff7a59",
                "text": "#f3f4f8",
                "textMuted": "#9ba3b4",
            },
            "border_radius": "rounded",
            "density": "compact",
            "card_size": "large",
            "font_scale": 110,
            "header_style": "solid",
            "reduce_motion": True,
        },
        "experience": {
            "default_view": "list",
            "default_page_size": 40,
            "default_sort": "rating",
            "default_order": "desc",
            "infinite_scroll": True,
            "show_ratings_on_cards": False,
            "show_original_titles": False,
            "show_quick_actions": True,
        },
        "ai": {
            "model": "gpt-4.1",
            "base_url": "https://example-ai.local/v1/",
            "fallback_enabled": False,
            "fallback_models": ["gpt-4o-mini"],
            "api_key": "sk-test-secret-key-9876",
        },
    }
    updated = client.patch("/api/v1/settings", json=patch_payload)
    assert updated.status_code == 200, updated.text
    up = updated.json()
    assert up["appearance"]["preset"] == "custom"
    assert up["appearance"]["custom_colors"]["accent"] == "#ff7a59"
    assert up["appearance"]["font_scale"] == 110
    assert up["experience"]["default_view"] == "list"
    assert up["experience"]["default_page_size"] == 40
    assert up["ai"]["model"] == "gpt-4.1"
    assert up["ai"]["base_url"] == "https://example-ai.local/v1"
    assert up["ai"]["fallback_enabled"] is False
    assert up["ai"]["configured"] is True
    assert up["ai"]["api_key_hint"] == "sk-t…9876"
    assert "sk-test-secret-key-9876" not in json.dumps(up)

    # Verify secret was written ONLY to .env and NEVER stored in SQLite app_settings
    env_text = temp_env.read_text(encoding="utf-8")
    assert "MEDIAVAULT_AI_API_KEY=sk-test-secret-key-9876" in env_text

    with SessionLocal() as db:
        ai_rec = db.get(AppSettingRecord, "ai")
        assert ai_rec is not None
        assert "sk-test-secret-key-9876" not in ai_rec.value_json
        assert "api_key" not in json.loads(ai_rec.value_json)

    # Verify changing AI model in Settings immediately affects Recommendations profile
    rec_profile = client.get("/api/v1/recommendations/profile")
    assert rec_profile.status_code == 200, rec_profile.text
    assert rec_profile.json()["model"] == "gpt-4.1"

    # Reset AI settings back cleanly for other tests
    client.patch(
        "/api/v1/settings",
        json={
            "ai": {
                "model": "gpt-4o-mini",
                "base_url": "https://api.openai.com/v1",
                "fallback_enabled": True,
            }
        },
    )


def test_simplified_imports_auto_compute_max_pages(client):
    res_job = client.post("/api/v1/imports", json={"source": "tmdb", "max_items": 200})
    assert res_job.status_code == 201, res_job.text
    job = res_job.json()
    assert job["max_items"] == 200
    assert job["page_size"] == 20
    assert job["max_pages"] >= 30

    res_explicit = client.post(
        "/api/v1/imports", json={"source": "tmdb", "max_items": 200, "max_pages": 2}
    )
    assert res_explicit.status_code == 201
    assert res_explicit.json()["max_pages"] == 2


def test_simplified_sync_auto_computes_max_pages():
    class FakeSyncAdapter(ImportAdapter):
        source = "fake"

        def health(self) -> AdapterHealth:
            return AdapterHealth(source=self.source, status=AdapterHealthStatus.AVAILABLE)

        def enumerate_pages(self, cursor: PageCursor) -> ImportPage:
            records = [
                {
                    "external_source": "fake",
                    "external_id": f"sync-{cursor.page}-{i}",
                    "category": "game",
                    "title_ru": f"Fake Game {cursor.page}-{i}",
                }
                for i in range(5)
            ]
            next_cursor = (
                PageCursor(page=cursor.page + 1, page_size=cursor.page_size)
                if cursor.page < 15
                else None
            )
            return ImportPage(records=records, next_cursor=next_cursor)

        def normalize(self, raw: dict) -> NormalizedItem:
            return NormalizedItem(**raw)

    svc = ImportService(retry_delay_seconds=0.0)
    svc.register_adapter(FakeSyncAdapter())
    app = FastAPI()
    app.include_router(imports_api.router)
    app.dependency_overrides[imports_api.get_import_service] = lambda: svc
    local_client = TestClient(app)

    sync_resp = local_client.post("/imports/sync", json={"source": "fake", "max_items": 50})
    assert sync_resp.status_code == 200, sync_resp.text
    body = sync_resp.json()
    assert body["max_items"] == 50
    assert body["max_pages"] >= 10
    assert body["status"] == "completed"

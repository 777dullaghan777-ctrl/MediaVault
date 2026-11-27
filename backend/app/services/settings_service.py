"""Application settings persistence service (AI, appearance, experience)."""

from __future__ import annotations

from datetime import datetime
import json
import os
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings
from app.database.models import AppSettingRecord
from app.schemas.settings import (
    AiSettingsRead,
    AppearanceSettings,
    AppSettingsRead,
    AppSettingsUpdate,
    ExperienceSettings,
)
from app.services.ai_client import (
    DEFAULT_FALLBACK_MODELS,
    mask_api_key,
    resolve_ai_config,
    upsert_env_var,
)

KEY_AI = "ai"
KEY_APPEARANCE = "appearance"
KEY_EXPERIENCE = "experience"


def _load_json_dict(db: Session, key: str) -> dict[str, Any]:
    rec = db.get(AppSettingRecord, key)
    if rec is None or not rec.value_json:
        return {}
    try:
        parsed = json.loads(rec.value_json)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _save_json_dict(db: Session, key: str, data: dict[str, Any]) -> None:
    payload = json.dumps(data, ensure_ascii=False)
    rec = db.get(AppSettingRecord, key)
    now = datetime.utcnow()
    if rec is None:
        rec = AppSettingRecord(key=key, value_json=payload, updated_at=now)
        db.add(rec)
    else:
        rec.value_json = payload
        rec.updated_at = now


def get_app_settings(db: Session) -> AppSettingsRead:
    ai_cfg = resolve_ai_config(db)
    ai_read = AiSettingsRead(
        model=ai_cfg.model,
        base_url=ai_cfg.base_url,
        fallback_enabled=ai_cfg.fallback_enabled,
        fallback_models=ai_cfg.fallback_models,
        configured=bool(ai_cfg.api_key),
        api_key_hint=mask_api_key(ai_cfg.api_key),
        proxy_url=ai_cfg.proxy_url,
    )

    appearance_raw = _load_json_dict(db, KEY_APPEARANCE)
    try:
        appearance = AppearanceSettings.model_validate(appearance_raw)
    except Exception:
        appearance = AppearanceSettings()

    experience_raw = _load_json_dict(db, KEY_EXPERIENCE)
    try:
        experience = ExperienceSettings.model_validate(experience_raw)
    except Exception:
        experience = ExperienceSettings()

    return AppSettingsRead(
        ai=ai_read,
        appearance=appearance,
        experience=experience,
    )


def update_app_settings(db: Session, payload: AppSettingsUpdate) -> AppSettingsRead:
    if payload.ai is not None:
        current_ai = _load_json_dict(db, KEY_AI)
        if payload.ai.model is not None:
            cleaned_model = payload.ai.model.strip()
            if cleaned_model:
                current_ai["model"] = cleaned_model
        if payload.ai.base_url is not None:
            cleaned_url = payload.ai.base_url.strip().rstrip("/")
            if cleaned_url:
                current_ai["base_url"] = cleaned_url
        if payload.ai.fallback_enabled is not None:
            current_ai["fallback_enabled"] = bool(payload.ai.fallback_enabled)
        if payload.ai.fallback_models is not None:
            cleaned_fallbacks = [
                m.strip() for m in payload.ai.fallback_models if isinstance(m, str) and m.strip()
            ]
            current_ai["fallback_models"] = cleaned_fallbacks or list(DEFAULT_FALLBACK_MODELS)

        # Ensure secrets NEVER touch SQLite: strip any accidental key and store only in .env
        current_ai.pop("api_key", None)
        _save_json_dict(db, KEY_AI, current_ai)

        if payload.ai.api_key is not None:
            cleaned_key = payload.ai.api_key.strip()
            if cleaned_key:
                upsert_env_var("MEDIAVAULT_AI_API_KEY", cleaned_key)
                os.environ["MEDIAVAULT_AI_API_KEY"] = cleaned_key
                settings.ai_api_key = cleaned_key

    if payload.appearance is not None:
        _save_json_dict(
            db,
            KEY_APPEARANCE,
            payload.appearance.model_dump(mode="json"),
        )

    if payload.experience is not None:
        _save_json_dict(
            db,
            KEY_EXPERIENCE,
            payload.experience.model_dump(mode="json"),
        )

    db.commit()
    return get_app_settings(db)

"""Settings endpoints: appearance, experience, and centralized AI configuration."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.schemas.settings import (
    AiModelsResponse,
    AiTestResponse,
    AppSettingsRead,
    AppSettingsUpdate,
)
from app.services import ai_client, settings_service

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", response_model=AppSettingsRead)
def get_settings(db: Session = Depends(get_db)) -> AppSettingsRead:
    return settings_service.get_app_settings(db)


@router.patch("", response_model=AppSettingsRead)
def update_settings(
    payload: AppSettingsUpdate,
    db: Session = Depends(get_db),
) -> AppSettingsRead:
    return settings_service.update_app_settings(db, payload)


@router.get("/ai/models", response_model=AiModelsResponse)
def list_ai_models(db: Session = Depends(get_db)) -> AiModelsResponse:
    models, source, detail = ai_client.list_provider_models(db)
    return AiModelsResponse(models=models, source=source, detail=detail)


@router.post("/ai/test", response_model=AiTestResponse)
def test_ai_connection(db: Session = Depends(get_db)) -> AiTestResponse:
    return ai_client.test_ai_connection(db)

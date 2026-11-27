"""AI recommendation endpoints powered by the configured OpenAI-compatible provider."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.session import get_db
from app.schemas.recommendations import (
    RecommendationProfileResponse,
    RecommendationRequest,
    RecommendationResponse,
)
from app.services import recommendations as recommendation_service

router = APIRouter(prefix="/recommendations", tags=["recommendations"])


@router.get("/profile", response_model=RecommendationProfileResponse)
def get_recommendation_profile(db: Session = Depends(get_db)) -> RecommendationProfileResponse:
    return recommendation_service.get_recommendation_profile(db)


@router.post("", response_model=RecommendationResponse)
def generate_recommendations(
    payload: RecommendationRequest,
    db: Session = Depends(get_db),
) -> RecommendationResponse:
    return recommendation_service.generate_recommendations(db, payload)

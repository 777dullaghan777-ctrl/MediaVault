"""Health and category endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models import Category
from app.database.session import get_db
from app.schemas.media import CatalogStatsResponse, CategoryRead
from app.services import media as media_service

router = APIRouter(tags=["system"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "mediavault-api", "version": "v1"}


@router.get("/categories", response_model=list[CategoryRead])
def list_categories(db: Session = Depends(get_db)) -> list[Category]:
    stmt = select(Category).order_by(Category.sort_order, Category.id)
    return list(db.scalars(stmt))


@router.get("/stats", response_model=CatalogStatsResponse)
def catalog_stats(db: Session = Depends(get_db)) -> CatalogStatsResponse:
    return media_service.get_catalog_stats(db)

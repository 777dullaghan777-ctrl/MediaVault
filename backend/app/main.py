"""FastAPI application factory for MediaVault API v1 + built SPA serving."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.api import backup as backup_router
from app.api import health as health_router
from app.api import imports as imports_router
from app.api import media as media_router
from app.api import recommendations as recommendations_router
from app.api import settings as settings_router
from app.config import REPO_DIR
from app.database.bootstrap import bootstrap

API_V1_PREFIX = "/api/v1"
FRONTEND_DIST_DIR = REPO_DIR / "frontend" / "dist"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Single documented schema path: Alembic migrations, then seed.
    bootstrap()
    yield


def _safe_dist_file(dist_dir: Path, relative_path: str) -> Path | None:
    if not relative_path:
        return None
    try:
        base = dist_dir.resolve()
        candidate = (base / relative_path).resolve()
        candidate.relative_to(base)
    except (OSError, ValueError):
        return None
    if candidate.is_file():
        return candidate
    return None


def create_app() -> FastAPI:
    app = FastAPI(
        title="MediaVault API",
        version="1.0.0",
        description="Локальное приложение для учёта медиатеки (русский, single-user).",
        lifespan=lifespan,
    )

    app.include_router(health_router.router, prefix=API_V1_PREFIX)
    app.include_router(media_router.router, prefix=API_V1_PREFIX)
    app.include_router(backup_router.router, prefix=API_V1_PREFIX)
    app.include_router(imports_router.router, prefix=API_V1_PREFIX)
    app.include_router(recommendations_router.router, prefix=API_V1_PREFIX)
    app.include_router(settings_router.router, prefix=API_V1_PREFIX)

    assets_dir = FRONTEND_DIST_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        file_candidate = _safe_dist_file(FRONTEND_DIST_DIR, full_path)
        if file_candidate is not None:
            return FileResponse(file_candidate)
        index_file = FRONTEND_DIST_DIR / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        return JSONResponse(
            status_code=503,
            content={
                "detail": "Frontend build not found. Run 'npm run build' in frontend/.",
            },
        )

    return app


app = create_app()

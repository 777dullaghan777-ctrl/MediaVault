"""Import adapters for MediaVault v1.

The base module defines the typed contract; rawg/anilist/tmdb are safe
stubs that never touch the network and raise until a live integration is
implemented and validated.
"""

from __future__ import annotations

from app.importers.anilist import ANILIST_API_URL, AniListAdapter
from app.importers.base import (
    ANIME_MOVIE_SOURCE_FORMAT,
    PC_PLATFORM_SLUG,
    AdapterHealth,
    AdapterHealthStatus,
    AdapterNotConfiguredError,
    EligibilityHook,
    ErrorClassifier,
    ImportErrorKind,
    ImportAdapter,
    ImportPage,
    NormalizedItem,
    PageCursor,
    PermanentImportError,
    RateLimitInfo,
    RateLimitPolicy,
    RawRecord,
    TransientImportError,
    default_error_classifier,
    pc_game_eligibility,
)
from app.importers.mangadex import MANGADEX_API_BASE_URL, MangaDexAdapter
from app.importers.rawg import (
    RAWG_API_BASE_URL,
    RAWG_GAMES_PATH,
    RawgAdapter,
)
from app.importers.tmdb import TMDB_API_BASE_URL, TmdbAdapter

__all__ = [
    "ANIME_MOVIE_SOURCE_FORMAT",
    "ANILIST_API_URL",
    "MANGADEX_API_BASE_URL",
    "PC_PLATFORM_SLUG",
    "RAWG_API_BASE_URL",
    "RAWG_GAMES_PATH",
    "TMDB_API_BASE_URL",
    "AdapterHealth",
    "AdapterHealthStatus",
    "AdapterNotConfiguredError",
    "AniListAdapter",
    "EligibilityHook",
    "ErrorClassifier",
    "ImportAdapter",
    "ImportErrorKind",
    "ImportPage",
    "MangaDexAdapter",
    "NormalizedItem",
    "PageCursor",
    "PermanentImportError",
    "RateLimitInfo",
    "RateLimitPolicy",
    "RawRecord",
    "RawgAdapter",
    "TmdbAdapter",
    "TransientImportError",
    "default_error_classifier",
    "pc_game_eligibility",
]

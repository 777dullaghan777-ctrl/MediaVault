"""Typed contract for MediaVault import adapters (v1).

An adapter turns one external source into normalized media records. The
contract is deliberately transport-agnostic: the service layer calls the
adapter; an adapter never touches the database and never performs network
I/O implicitly. Live API integrations are opt-in — until one is implemented
and validated against the real API, the adapter raises instead of pretending
to work (see the RAWG/AniList/TMDB stubs in this package).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import date, datetime
from enum import StrEnum
import importlib.util
import os
import socket
from typing import Any, TypeAlias
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, HttpUrl

from app.database.models import CategoryCode

# Mirrors the v1 classification rule enforced by app/services/media.py:
# a full-length anime feature always lands in the "animation" category.
ANIME_MOVIE_SOURCE_FORMAT = "anime_movie"

#: A raw record exactly as delivered by the external API (JSON-like dict).
RawRecord: TypeAlias = dict[str, Any]


# --- error classification ----------------------------------------------------


class ImportErrorKind(StrEnum):
    """How the service should react to an adapter error."""

    TRANSIENT = "transient"  # worth retrying (rate limit, 5xx, network hiccup)
    PERMANENT = "permanent"  # retrying cannot help (auth, schema, bad request)


class TransientImportError(Exception):
    """A retryable error: rate limiting, transient 5xx, network hiccups."""


class PermanentImportError(Exception):
    """A non-retryable error: auth failure, invalid request, schema mismatch."""


class AdapterNotConfiguredError(PermanentImportError):
    """The adapter cannot run because its credentials are not configured."""


#: Hook deciding whether an exception is retryable. Unknown errors must be
#: classified as PERMANENT — never retry what you do not understand.
ErrorClassifier: TypeAlias = Callable[[Exception], ImportErrorKind]


def default_error_classifier(exc: Exception) -> ImportErrorKind:
    if isinstance(exc, TransientImportError):
        return ImportErrorKind.TRANSIENT
    return ImportErrorKind.PERMANENT


# --- cursor & page models -----------------------------------------------------


class PageCursor(BaseModel):
    """Opaque pagination checkpoint for one import run.

    ``page``/``page_size`` cover page-number based APIs (RAWG, TMDB,
    AniList); ``token`` carries an opaque continuation token for APIs that
    use one instead. The cursor always points at the page to fetch NEXT.
    """

    page: int = Field(ge=1)
    page_size: int = Field(ge=1)
    token: str | None = None


class RateLimitInfo(BaseModel):
    """Rate-limit metadata reported by an adapter for one response."""

    limit: int | None = None
    remaining: int | None = None
    reset_at: datetime | None = None


class RateLimitPolicy(BaseModel):
    """The adapter's local request budget.

    ``min_interval_seconds`` is a conservative LOCAL policy (a lower bound
    the importer respects between page fetches), not a claim about what the
    upstream API allows.
    """

    min_interval_seconds: float = 0.0


class ImportPage(BaseModel):
    """One page of raw records plus the continuation cursor."""

    records: list[RawRecord] = Field(default_factory=list)
    next_cursor: PageCursor | None = None  # None -> no more pages
    rate_limit: RateLimitInfo | None = None


# --- normalized result model ----------------------------------------------------


class NormalizedItem(BaseModel):
    """A media record normalized into the MediaVault v1 shape.

    Field constraints mirror ``MediaItemCreate`` so that invalid adapter
    output fails at the normalize stage (counted as an item error) instead
    of crashing an import run.
    """

    external_source: str = Field(min_length=1, max_length=32)
    external_id: str = Field(min_length=1, max_length=128)
    category: CategoryCode
    title_ru: str = Field(min_length=1, max_length=500)
    title_original: str | None = Field(default=None, max_length=500)
    title_en: str | None = Field(default=None, max_length=500)
    alt_titles: str | None = None
    description: str | None = None
    release_date: date | None = None
    release_year: int | None = Field(default=None, ge=1800, le=2100)
    image_url: HttpUrl | None = None
    rating: float | None = Field(default=None, ge=0.0, le=10.0)
    logo_url: HttpUrl | None = None
    backdrop_url: HttpUrl | None = None
    screenshots: tuple[HttpUrl, ...] = ()
    source_format: str | None = Field(default=None, max_length=32)
    publication_status: str | None = Field(default=None, max_length=32)
    #: Normalized platform slugs (e.g. "pc"); used by eligibility hooks.
    platforms: tuple[str, ...] = ()
    is_dlc: bool = False

    def effective_category(self) -> CategoryCode:
        """Apply the v1 classification rule: anime movies go to animation."""
        if self.source_format == ANIME_MOVIE_SOURCE_FORMAT:
            return CategoryCode.ANIMATION
        return self.category

    @property
    def external_identity(self) -> tuple[CategoryCode, str, str]:
        """Identity used for idempotent imports (matches the DB unique rule)."""
        return (self.effective_category(), self.external_source, self.external_id)


# --- eligibility ---------------------------------------------------------------

PC_PLATFORM_SLUG = "pc"

#: Decides whether a normalized record belongs in the import scope.
#: Example: PC-game eligibility — accept when PC is among the platforms or
#: when the record carries no platform information at all.
EligibilityHook: TypeAlias = Callable[[NormalizedItem], bool]


def pc_game_eligibility(item: NormalizedItem) -> bool:
    """PC-game eligibility hook: game records must not be DLC and must include PC if they list platforms."""
    if item.is_dlc:
        return False
    return not item.platforms or PC_PLATFORM_SLUG in item.platforms


# --- health --------------------------------------------------------------------


class AdapterHealthStatus(StrEnum):
    AVAILABLE = "available"          # live integration works
    NOT_IMPLEMENTED = "not_implemented"  # configured, but live calls are not wired
    NOT_CONFIGURED = "not_configured"    # required credentials missing
    ERROR = "error"                      # health probe itself failed


class AdapterHealth(BaseModel):
    source: str
    status: AdapterHealthStatus
    detail: str | None = None


# --- the adapter contract --------------------------------------------------------


class ImportAdapter(ABC):
    """Contract every import source must implement.

    Implementations must be safe to construct and cheap: no network calls in
    constructors or ``health()``. ``enumerate_pages``/``normalize`` are the
    only places allowed to reach the outside world, and only in a live
    implementation.
    """

    #: Unique source code (also used as ``external_source`` on persisted items).
    source: str

    #: Local request budget the import service respects between page fetches.
    rate_limit_policy: RateLimitPolicy = RateLimitPolicy()

    #: Optional default eligibility hook (declare with ``staticmethod``).
    eligibility: EligibilityHook | None = None

    @abstractmethod
    def health(self) -> AdapterHealth:
        """Report readiness without any network I/O."""

    @abstractmethod
    def enumerate_pages(self, cursor: PageCursor) -> ImportPage:
        """Fetch one page of raw records starting at ``cursor``."""

    @abstractmethod
    def normalize(self, raw: RawRecord) -> NormalizedItem:
        """Convert one raw record into a :class:`NormalizedItem`."""

    def search_external(self, query: str, *, limit: int = 10) -> list[NormalizedItem]:
        """Search the external catalog by text query or ID/URL and return normalized items."""
        raise PermanentImportError(f"Adapter '{self.source}' does not support live search")


def resolve_outbound_proxy(configured_proxy: str | None = None) -> str | None:
    """Resolve optional outbound HTTP/SOCKS proxy URL.

    If a ``socks5://`` proxy is configured without ``socksio`` installed,
    rewrite the scheme to ``http://`` because local clients like Happ expose
    both HTTP and SOCKS5 on the same port. When the proxy targets localhost and
    its port is not listening, fall back to direct connections (``None``).
    """
    from app.config import settings

    candidate = (
        configured_proxy
        or os.environ.get("MEDIAVAULT_PROXY_URL")
        or settings.proxy_url
        or os.environ.get("HTTPS_PROXY")
        or os.environ.get("HTTP_PROXY")
        or os.environ.get("https_proxy")
        or os.environ.get("http_proxy")
    )
    if not candidate or not candidate.strip():
        return None
    proxy = candidate.strip()

    lowered = proxy.lower()
    if lowered.startswith(("socks5://", "socks5h://")) and importlib.util.find_spec("socksio") is None:
        _, rest = proxy.split("://", 1)
        proxy = f"http://{rest}"

    parsed = urlsplit(proxy)
    if parsed.hostname in {"127.0.0.1", "localhost"} and parsed.port:
        try:
            with socket.create_connection((parsed.hostname, parsed.port), timeout=0.25):
                pass
        except OSError:
            return None
    return proxy

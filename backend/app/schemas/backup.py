"""Pydantic DTOs (request/response models) for the backup endpoints.

The archive itself is described by :class:`BackupManifest`, which mirrors
``manifest.json`` inside a backup ZIP. A ``name`` is always a *file name*
inside the configured backup directory — never a path — so traversal is
rejected by validation, not by string surgery in the endpoint.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Archive file names: letters, digits, dot, dash, underscore, ending in .zip.
ARCHIVE_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*\.zip$"
ARCHIVE_NAME_RE = re.compile(ARCHIVE_NAME_PATTERN)


class BackupDatabaseEntry(BaseModel):
    """The payload entry recorded in the manifest."""

    path: str
    size_bytes: int = Field(ge=1)
    sha256: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class BackupManifest(BaseModel):
    """Validated view of ``manifest.json`` (extra keys are preserved)."""

    model_config = ConfigDict(extra="allow")

    format: str
    format_version: int
    app_version: str
    schema_version: str | None = None
    created_at: datetime
    database: BackupDatabaseEntry
    counts: dict[str, int] = Field(default_factory=dict)
    secrets_included: bool = False
    note: str | None = None
    excluded: list[str] = Field(default_factory=list)


class BackupCreateRequest(BaseModel):
    """Body for ``POST /backup/create`` (both fields optional)."""

    note: str | None = Field(default=None, max_length=500)
    app_version: str | None = Field(default=None, max_length=32)


class BackupInfo(BaseModel):
    """One archive in the backup directory."""

    name: str
    size_bytes: int = Field(ge=0)
    modified_at: datetime


class BackupListResponse(BaseModel):
    items: list[BackupInfo]
    total: int


class BackupCreateResponse(BaseModel):
    name: str
    archive_sha256: str
    archive_size_bytes: int
    database_sha256: str
    database_size_bytes: int
    manifest: BackupManifest


class BackupTargetRequest(BaseModel):
    """Body that names an existing archive in the backup directory."""

    name: str = Field(min_length=5, max_length=200, pattern=ARCHIVE_NAME_PATTERN)

    @field_validator("name")
    @classmethod
    def _reject_path_components(cls, value: str) -> str:
        # Belt and braces: the pattern already forbids separators.
        if "/" in value or "\\" in value or value in {".", ".."}:
            raise ValueError("name must be a file name inside the backup directory")
        if not ARCHIVE_NAME_RE.match(value):
            raise ValueError("name must match <archive>.zip")
        return value


class BackupValidateRequest(BackupTargetRequest):
    pass


class BackupValidationResponse(BaseModel):
    name: str
    valid: bool
    problems: list[str]
    manifest: BackupManifest | None = None
    archive_sha256: str | None = None
    archive_size_bytes: int | None = None
    database_sha256: str | None = None
    database_size_bytes: int | None = None
    schema_version: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    entries: list[str] = Field(default_factory=list)


class BackupRestoreRequest(BackupTargetRequest):
    """Body for ``POST /backup/restore``.

    ``confirm`` must be ``true`` explicitly: restoring replaces the live
    database file, and a forgotten flag must not be able to start it.
    """

    confirm: bool = False


class BackupRestoreResponse(BaseModel):
    name: str
    restored: bool
    database_sha256: str
    database_size_bytes: int
    schema_version: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    previous_copy: str | None = None
    manifest: BackupManifest


class BackupRestoreErrorDetail(BaseModel):
    """Shape of the 422 detail when an archive cannot be restored."""

    message: str
    problems: list[str] = Field(default_factory=list)


def manifest_from_dict(payload: dict[str, Any] | None) -> BackupManifest | None:
    """Best-effort conversion used by the read-only endpoints.

    Validation runs before this, so a failure here means the manifest is not
    representable by the DTO; the endpoint then reports it as invalid instead
    of pretending the archive is usable.
    """
    if payload is None:
        return None
    return BackupManifest.model_validate(payload)

"""Backup and restore for the MediaVault SQLite database.

Why this module is safe
-----------------------

* **Consistent snapshot.** The snapshot is taken with the SQLite online-backup
  API (``sqlite3.Connection.backup``), never with a file copy. Copying a
  WAL-mode database without its ``-wal`` companion silently produces a corrupt
  file; the backup API produces a transactionally consistent single file while
  the application keeps writing.
* **Allow-listed ZIP layout.** An archive contains exactly::

      manifest.json
      database/mediavault.db

  Anything else is rejected. Members are never handed to ``extractall``: every
  name is inspected first (no absolute paths, no drive letters, no backslash
  separators, no ``..`` segments, no symlinks, no duplicates, no encryption).
  An archive therefore cannot place a file outside its own extraction target.
* **Manifest with an explicit checksum.** ``manifest.json`` records the
  application version, the Alembic schema revision, a UTC timestamp, the
  payload size, its SHA-256 and per-table row counts. Reading an archive
  re-computes the checksum from the stored bytes; the manifest is never
  trusted on its own.
* **No secrets.** The archive is built from an allow-list, not a directory
  scan, so ``.env``, logs, WAL/SHM sidecars and API keys can never end up
  inside it — even when they sit next to the database. Nothing network-facing
  happens here: no sockets, no subprocesses.
* **Validated restore.** The payload is written to a temporary file *in the
  target directory* (same filesystem, so the final swap is atomic), then
  verified (SHA-256, ``PRAGMA integrity_check``, ``PRAGMA foreign_key_check``,
  required tables, schema revision, row counts) and only then installed with
  ``os.replace``. Validation failures leave the live database byte-identical.
  The previous database is snapshotted first and restored if the post-swap
  verification fails.

The module is also a small CLI (``python -m app.services.backup_service``) so
the Windows scripts can back up and validate without the HTTP server running.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import uuid
import zipfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

# --- archive contract -------------------------------------------------------

BACKUP_FORMAT = "mediavault-backup"
BACKUP_FORMAT_VERSION = 1
SUPPORTED_FORMAT_VERSIONS = frozenset({BACKUP_FORMAT_VERSION})

MANIFEST_ENTRY_NAME = "manifest.json"
DATABASE_ENTRY_NAME = "database/mediavault.db"
ALLOWED_ENTRY_NAMES = frozenset({MANIFEST_ENTRY_NAME, DATABASE_ENTRY_NAME})

REQUIRED_TABLES = ("alembic_version", "categories", "media_items", "user_library")
COUNTED_TABLES = ("categories", "media_items", "user_library")

# Keep a copy of the SQLite file next to the database when it is replaced.
PRE_RESTORE_SUFFIX = ".pre-restore"

# Defensive limits: a backup of a single-user library is far smaller than this.
MAX_ARCHIVE_BYTES = 4 * 1024 * 1024 * 1024
MAX_PAYLOAD_BYTES = 4 * 1024 * 1024 * 1024
SQLITE_MAGIC = b"SQLite format 3\x00"
SQLITE_READONLY_URI_TEMPLATE = "file:{path}?mode=ro"

APP_VERSION = "1.0.0"

_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")


# --- errors -----------------------------------------------------------------


class BackupError(RuntimeError):
    """Base class for every backup/restore failure."""


class BackupSourceError(BackupError):
    """The database that should be backed up cannot be read."""


class BackupValidationError(BackupError):
    """An archive is structurally invalid, unsafe, or fails its checks.

    ``problems`` is a list of human-readable findings; the live database is
    guaranteed untouched when this is raised from :func:`restore_backup`.
    """

    def __init__(self, archive_path: Path, problems: list[str]) -> None:
        self.archive_path = Path(archive_path)
        self.problems = list(problems)
        joined = "; ".join(self.problems) or "unknown validation failure"
        super().__init__(f"{self.archive_path.name} failed validation: {joined}")


class BackupRestoreError(BackupError):
    """The swap itself failed; the previous database was put back."""


# --- reports ----------------------------------------------------------------


@dataclass(frozen=True)
class BackupReport:
    archive_path: Path
    archive_sha256: str
    archive_size_bytes: int
    database_sha256: str
    database_size_bytes: int
    manifest: dict[str, Any]


@dataclass(frozen=True)
class ValidationReport:
    archive_path: Path
    valid: bool
    problems: list[str] = field(default_factory=list)
    manifest: dict[str, Any] | None = None
    archive_sha256: str | None = None
    archive_size_bytes: int | None = None
    database_sha256: str | None = None
    database_size_bytes: int | None = None
    schema_version: str | None = None
    counts: dict[str, int] = field(default_factory=dict)
    entries: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RestoreReport:
    database_path: Path
    restored: bool
    database_sha256: str
    database_size_bytes: int
    manifest: dict[str, Any]
    schema_version: str | None
    counts: dict[str, int]
    previous_copy: Path | None = None


@dataclass(frozen=True)
class ArchiveInfo:
    path: Path
    name: str
    size_bytes: int
    modified_at: datetime


# --- low level helpers ------------------------------------------------------


def utc_now() -> datetime:
    return datetime.now(UTC)


def format_timestamp(moment: datetime) -> str:
    """ISO-8601 UTC with a trailing ``Z`` (stable across Python versions)."""
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def sqlite_path_from_url(database_url: str) -> Path | None:
    """Extract a filesystem path from a SQLite SQLAlchemy URL.

    Returns ``None`` for in-memory or non-SQLite URLs, which cannot be backed
    up as files.
    """
    for prefix in ("sqlite+pysqlite:///", "sqlite:///"):
        if database_url.startswith(prefix):
            raw = database_url[len(prefix):].split("?", 1)[0]
            if not raw or raw.startswith(":memory:"):
                return None
            return Path(raw)
    return None


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _connect_readonly(path: Path) -> sqlite3.Connection:
    """Open an existing database without ever creating or modifying it."""
    uri = SQLITE_READONLY_URI_TEMPLATE.format(
        path=quote(path.resolve().as_posix(), safe="/:")
    )
    connection = sqlite3.connect(uri, uri=True, timeout=10.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=5000")
    return connection


def _remove_sqlite_companions(database_path: Path) -> None:
    """Drop stale WAL/SHM sidecars that belong to a replaced database file."""
    for suffix in ("-wal", "-shm"):
        companion = database_path.with_name(database_path.name + suffix)
        try:
            companion.unlink()
        except FileNotFoundError:
            continue


def _table_names(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    return {row[0] for row in rows}


def read_schema_version(connection: sqlite3.Connection) -> str | None:
    """Current Alembic revision, or ``None`` when the table is absent."""
    if "alembic_version" not in _table_names(connection):
        return None
    row = connection.execute(
        "SELECT version_num FROM alembic_version WHERE version_num IS NOT NULL LIMIT 1"
    ).fetchone()
    return str(row[0]) if row else None


def _read_counts(connection: sqlite3.Connection) -> dict[str, int]:
    present = _table_names(connection)
    return {
        table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        for table in COUNTED_TABLES
        if table in present
    }


# --- archive validation -----------------------------------------------------


def unsafe_entry_reason(name: str) -> str | None:
    """Return why a ZIP member name is unsafe, or ``None`` when it is fine.

    The check is deliberately paranoid: a backup archive may only contain the
    two allow-listed POSIX paths, so any name that could ever escape an
    extraction directory is rejected even if we never extract by name.
    """
    if not name:
        return "empty entry name"
    if name != name.strip():
        return "leading or trailing whitespace"
    if "\x00" in name:
        return "NUL byte in entry name"
    if "\\" in name:
        return "backslash separators are not allowed"
    if name.startswith("/") or name.startswith("~"):
        return "absolute path"
    if _DRIVE_LETTER_RE.match(name):
        return "drive-letter path"
    if ".." in PurePosixPath(name).parts:
        return "path traversal ('..' segment)"
    if PurePosixPath(name).as_posix() != name:
        return "non-normalized path"
    return None


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    return (info.external_attr >> 16) & 0o170000 == 0o120000


def _parse_timestamp(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _structure_problems(infos: list[zipfile.ZipInfo]) -> list[str]:
    problems: list[str] = []
    seen: set[str] = set()
    declared_bytes = 0
    for info in infos:
        name = info.filename
        if name in seen:
            problems.append(f"duplicate archive entry: {name!r}")
            continue
        seen.add(name)
        if info.is_dir():
            problems.append(f"directory entry is not allowed: {name!r}")
            continue
        reason = unsafe_entry_reason(name)
        if reason is not None:
            problems.append(f"unsafe archive entry name: {name!r} ({reason})")
            continue
        if name not in ALLOWED_ENTRY_NAMES:
            problems.append(f"unexpected archive entry: {name!r}")
            continue
        if _is_symlink(info):
            problems.append(f"symlink entry is not allowed: {name!r}")
            continue
        if info.flag_bits & 0x1:
            problems.append(f"encrypted archive entry is not supported: {name!r}")
        declared_bytes += info.file_size

    for required in (MANIFEST_ENTRY_NAME, DATABASE_ENTRY_NAME):
        if required not in seen:
            problems.append(f"required archive entry is missing: {required!r}")
    if declared_bytes > MAX_PAYLOAD_BYTES:
        problems.append("archive declares more uncompressed data than supported")
    return problems


def _manifest_problems(manifest: Any) -> list[str]:
    if not isinstance(manifest, dict):
        return ["manifest is not a JSON object"]

    problems: list[str] = []
    if manifest.get("format") != BACKUP_FORMAT:
        problems.append(f"unexpected archive format: {manifest.get('format')!r}")
    if manifest.get("format_version") not in SUPPORTED_FORMAT_VERSIONS:
        problems.append(
            f"unsupported archive format version: {manifest.get('format_version')!r}"
        )

    app_version = manifest.get("app_version")
    if not isinstance(app_version, str) or not app_version.strip():
        problems.append("manifest does not record app_version")
    schema_version = manifest.get("schema_version")
    if not isinstance(schema_version, str) or not schema_version.strip():
        problems.append("manifest does not record schema_version")
    created_at = manifest.get("created_at")
    if not isinstance(created_at, str) or _parse_timestamp(created_at) is None:
        problems.append("manifest created_at is not an ISO-8601 timestamp")

    database = manifest.get("database")
    if not isinstance(database, dict):
        problems.append("manifest has no database section")
    else:
        if database.get("path") != DATABASE_ENTRY_NAME:
            problems.append(
                f"manifest database path must be {DATABASE_ENTRY_NAME!r}, "
                f"got {database.get('path')!r}"
            )
        sha256 = database.get("sha256")
        if not isinstance(sha256, str) or re.fullmatch(r"[0-9a-f]{64}", sha256) is None:
            problems.append("manifest database sha256 is not a hex SHA-256 digest")
        size_bytes = database.get("size_bytes")
        if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes <= 0:
            problems.append("manifest database size_bytes must be a positive integer")

    counts = manifest.get("counts")
    if not isinstance(counts, dict) or any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in counts.values()
    ):
        problems.append("manifest counts must map table names to non-negative integers")

    if manifest.get("secrets_included") is not False:
        problems.append("manifest does not assert secrets_included=false; refusing")

    return problems


def _extract_payload(
    archive: zipfile.ZipFile, destination: Path
) -> tuple[str | None, int, list[str]]:
    """Stream the database member to ``destination`` while hashing it.

    Never uses ``extractall``: the byte stream is bounded and the name comes
    from the allow-list checked by :func:`_structure_problems`.
    """
    problems: list[str] = []
    digest = hashlib.sha256()
    written = 0
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with archive.open(DATABASE_ENTRY_NAME) as source, destination.open("wb") as target:
            while True:
                chunk = source.read(1 << 16)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_PAYLOAD_BYTES:
                    problems.append("database payload exceeds the supported size limit")
                    break
                digest.update(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError) as exc:
        problems.append(f"cannot read archive entry {DATABASE_ENTRY_NAME!r}: {exc}")
        return None, written, problems
    if problems:
        return None, written, problems
    return digest.hexdigest(), written, problems


def validate_archive(archive_path: Path | str) -> ValidationReport:
    """Fully inspect an archive: structure, checksums, manifest, SQLite health.

    Returns a report instead of raising for bad *content*; only a missing file
    raises. Nothing is written outside a private temporary directory.
    """
    archive_path = Path(archive_path)
    if not archive_path.is_file():
        raise BackupError(f"archive not found: {archive_path}")

    archive_sha256 = hash_file(archive_path)
    archive_size_bytes = archive_path.stat().st_size
    common: dict[str, Any] = {
        "archive_path": archive_path,
        "archive_sha256": archive_sha256,
        "archive_size_bytes": archive_size_bytes,
    }

    if archive_size_bytes == 0:
        return ValidationReport(valid=False, problems=["archive is empty"], **common)
    if archive_size_bytes > MAX_ARCHIVE_BYTES:
        return ValidationReport(
            valid=False,
            problems=["archive is larger than the supported size limit"],
            **common,
        )
    if not zipfile.is_zipfile(archive_path):
        return ValidationReport(
            valid=False, problems=["archive is not a ZIP file"], **common
        )

    problems: list[str] = []
    manifest: dict[str, Any] | None = None
    entries: list[str] = []
    database_sha256: str | None = None
    database_size_bytes: int | None = None
    schema_version: str | None = None
    counts: dict[str, int] = {}

    with tempfile.TemporaryDirectory(prefix="mediavault-backup-") as workdir:
        try:
            with zipfile.ZipFile(archive_path) as archive:
                infos = archive.infolist()
                entries = [info.filename for info in infos]
                problems.extend(_structure_problems(infos))
                if problems:
                    return ValidationReport(
                        valid=False, problems=problems, entries=entries, **common
                    )

                crc_failure = archive.testzip()
                if crc_failure is not None:
                    problems.append(
                        f"CRC check failed for entry {crc_failure!r}: the archive is corrupt"
                    )

                try:
                    raw_manifest = archive.read(MANIFEST_ENTRY_NAME)
                except (zipfile.BadZipFile, RuntimeError, OSError, EOFError) as exc:
                    problems.append(f"cannot read {MANIFEST_ENTRY_NAME!r}: {exc}")
                    return ValidationReport(
                        valid=False, problems=problems, entries=entries, **common
                    )

                try:
                    manifest = json.loads(raw_manifest.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    problems.append(f"manifest is not valid JSON: {exc}")
                    return ValidationReport(
                        valid=False, problems=problems, entries=entries, **common
                    )

                problems.extend(_manifest_problems(manifest))
                if problems:
                    return ValidationReport(
                        valid=False,
                        problems=problems,
                        manifest=manifest,
                        entries=entries,
                        **common,
                    )

                payload_path = Path(workdir) / "payload.db"
                database_sha256, database_size_bytes, payload_problems = _extract_payload(
                    archive, payload_path
                )
                problems.extend(payload_problems)
                if problems:
                    return ValidationReport(
                        valid=False,
                        problems=problems,
                        manifest=manifest,
                        entries=entries,
                        database_sha256=database_sha256,
                        database_size_bytes=database_size_bytes,
                        **common,
                    )

                recorded = manifest["database"]
                if database_size_bytes != recorded["size_bytes"]:
                    problems.append(
                        f"checksum/size mismatch for {DATABASE_ENTRY_NAME!r}: manifest says "
                        f"{recorded['size_bytes']} bytes, payload has {database_size_bytes}"
                    )
                if database_sha256 != recorded["sha256"]:
                    problems.append(
                        f"checksum mismatch for {DATABASE_ENTRY_NAME!r}: manifest says "
                        f"{recorded['sha256']}, payload has {database_sha256}"
                    )
                if problems:
                    return ValidationReport(
                        valid=False,
                        problems=problems,
                        manifest=manifest,
                        entries=entries,
                        database_sha256=database_sha256,
                        database_size_bytes=database_size_bytes,
                        **common,
                    )

                inspection = _inspect_database(
                    payload_path,
                    expected_schema_version=manifest["schema_version"],
                    expected_counts=manifest.get("counts") or {},
                )
                problems.extend(inspection.problems)
                schema_version = inspection.schema_version
                counts = dict(inspection.counts)
        except zipfile.BadZipFile as exc:
            problems.append(f"archive is corrupt: {exc}")
        except OSError as exc:
            problems.append(f"archive cannot be read: {exc}")

    return ValidationReport(
        valid=not problems,
        problems=problems,
        manifest=manifest,
        entries=entries,
        database_sha256=database_sha256,
        database_size_bytes=database_size_bytes,
        schema_version=schema_version,
        counts=counts,
        **common,
    )


def list_archives(directory: Path | str) -> list[ArchiveInfo]:
    """Archives in ``directory``, newest first. Missing directory -> empty."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    items: list[ArchiveInfo] = []
    for path in directory.glob("*.zip"):
        if not path.is_file():
            continue
        stat = path.stat()
        items.append(
            ArchiveInfo(
                path=path,
                name=path.name,
                size_bytes=stat.st_size,
                modified_at=datetime.fromtimestamp(stat.st_mtime, UTC),
            )
        )
    items.sort(key=lambda item: (item.modified_at, item.name), reverse=True)
    return items


# --- consistent snapshot ----------------------------------------------------


def _snapshot_database(source: Path, destination: Path) -> None:
    """Write a transactionally consistent copy of ``source`` to ``destination``.

    Uses ``sqlite3.Connection.backup`` (the online backup API), which works
    while the application keeps writing and cannot observe a half-written WAL
    frame. The result is converted to DELETE journal mode so the artifact is a
    single self-contained file rather than a file that needs its ``-wal``.
    """
    if not source.is_file():
        raise BackupSourceError(f"database not found: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        source_connection = _connect_readonly(source)
    except sqlite3.Error as exc:  # pragma: no cover - defensive
        raise BackupSourceError(f"cannot open database {source}: {exc}") from exc
    try:
        target_connection = sqlite3.connect(destination)
        try:
            source_connection.backup(target_connection, pages=256, sleep=0.05)
            target_connection.execute("PRAGMA journal_mode=DELETE")
        except sqlite3.Error as exc:
            raise BackupSourceError(
                f"cannot snapshot database {source}: {exc}"
            ) from exc
        finally:
            target_connection.close()
    finally:
        source_connection.close()


@dataclass(frozen=True)
class _DatabaseInspection:
    problems: list[str]
    schema_version: str | None
    counts: dict[str, int]
    size_bytes: int


def _inspect_database(
    path: Path,
    *,
    expected_schema_version: str | None = None,
    expected_counts: dict[str, int] | None = None,
) -> _DatabaseInspection:
    """Check that ``path`` is an intact MediaVault SQLite database."""
    problems: list[str] = []
    if not path.is_file():
        return _DatabaseInspection(["database file is missing"], None, {}, 0)
    size_bytes = path.stat().st_size
    if size_bytes == 0:
        return _DatabaseInspection(["database payload is empty"], None, {}, 0)

    with path.open("rb") as handle:
        if handle.read(len(SQLITE_MAGIC)) != SQLITE_MAGIC:
            return _DatabaseInspection(
                ["database payload is not a SQLite 3 file"], None, {}, size_bytes
            )

    try:
        connection = _connect_readonly(path)
    except sqlite3.Error as exc:
        return _DatabaseInspection(
            [f"database payload is not a readable SQLite file: {exc}"], None, {}, size_bytes
        )

    try:
        try:
            tables = _table_names(connection)
        except sqlite3.DatabaseError as exc:
            return _DatabaseInspection(
                [f"database payload is not a readable SQLite file: {exc}"], None, {}, size_bytes
            )

        integrity = [str(row[0]) for row in connection.execute("PRAGMA integrity_check")]
        if integrity != ["ok"]:
            problems.append(
                "integrity_check failed: " + "; ".join(integrity[:5])
            )

        foreign_key_issues = connection.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_key_issues:
            problems.append(
                f"foreign_key_check reported {len(foreign_key_issues)} violation(s)"
            )

        missing = [table for table in REQUIRED_TABLES if table not in tables]
        if missing:
            problems.append(
                "database payload is missing required table(s): " + ", ".join(missing)
            )

        schema_version = read_schema_version(connection)
        if schema_version is None and not missing:
            problems.append("database payload has no Alembic schema revision")

        counts = _read_counts(connection)
    finally:
        connection.close()

    if expected_schema_version and schema_version != expected_schema_version:
        problems.append(
            f"schema revision mismatch: manifest says {expected_schema_version!r}, "
            f"database says {schema_version!r}"
        )
    for table, expected in (expected_counts or {}).items():
        actual = counts.get(table)
        if actual is None:
            problems.append(f"row count check impossible: table {table!r} is missing")
        elif actual != expected:
            problems.append(
                f"row count mismatch for {table}: manifest says {expected}, database has {actual}"
            )

    return _DatabaseInspection(problems, schema_version, counts, size_bytes)


# --- archive creation -------------------------------------------------------


def create_backup(
    database_path: Path | str,
    archive_path: Path | str,
    *,
    app_version: str = APP_VERSION,
    note: str | None = None,
    created_at: datetime | None = None,
    overwrite: bool = False,
) -> BackupReport:
    """Write a consistent, checksummed backup archive of ``database_path``."""
    database_path = Path(database_path)
    archive_path = Path(archive_path)
    if archive_path.exists() and not overwrite:
        raise BackupError(f"archive already exists: {archive_path}")

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    snapshot_path = archive_path.parent / f".{archive_path.name}.snapshot-{token}.db"
    partial_path = archive_path.with_name(archive_path.name + ".partial")

    try:
        _snapshot_database(database_path, snapshot_path)
        inspection = _inspect_database(snapshot_path)
        if inspection.problems:
            raise BackupSourceError(
                "source database cannot be backed up: "
                + "; ".join(inspection.problems)
            )

        database_sha256 = hash_file(snapshot_path)
        database_size_bytes = snapshot_path.stat().st_size
        manifest: dict[str, Any] = {
            "format": BACKUP_FORMAT,
            "format_version": BACKUP_FORMAT_VERSION,
            "app_version": app_version,
            "schema_version": inspection.schema_version,
            "created_at": format_timestamp(created_at or utc_now()),
            "database": {
                "path": DATABASE_ENTRY_NAME,
                "size_bytes": database_size_bytes,
                "sha256": database_sha256,
            },
            "counts": dict(inspection.counts),
            "secrets_included": False,
            "excluded": [".env", "*.log", "*.db-wal", "*.db-shm", "API keys/tokens"],
            "note": note,
        }

        # Write to a sibling then rename: a crash mid-write never leaves a
        # truncated file under the real archive name.
        with zipfile.ZipFile(
            partial_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as archive:
            archive.writestr(
                MANIFEST_ENTRY_NAME,
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"),
            )
            archive.write(snapshot_path, DATABASE_ENTRY_NAME)
        os.replace(partial_path, archive_path)
    finally:
        snapshot_path.unlink(missing_ok=True)
        partial_path.unlink(missing_ok=True)

    return BackupReport(
        archive_path=archive_path,
        archive_sha256=hash_file(archive_path),
        archive_size_bytes=archive_path.stat().st_size,
        database_sha256=manifest["database"]["sha256"],
        database_size_bytes=database_size_bytes,
        manifest=manifest,
    )


# --- restore ----------------------------------------------------------------


def _checkpoint_for_copy(database_path: Path) -> None:
    """Fold the WAL into the main file so a byte copy is complete.

    A raw copy of a WAL-mode database without its ``-wal`` sidecar loses
    committed transactions, so the WAL is truncated first. If the checkpoint
    cannot run (another writer holds it) the caller falls back to the backup
    API, which is always consistent but may not be byte-identical.
    """
    connection = sqlite3.connect(database_path, timeout=10.0)
    try:
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.commit()
    finally:
        connection.close()


def _copy_previous_database(database_path: Path) -> Path:
    """Keep the pre-restore database so a failed swap can be undone."""
    temporary_copy = database_path.with_name(
        f".{database_path.name}{PRE_RESTORE_SUFFIX}-{uuid.uuid4().hex}.rollback"
    )
    try:
        _checkpoint_for_copy(database_path)
        shutil.copy2(database_path, temporary_copy)
    except (OSError, sqlite3.Error):
        # Fall back to a consistent snapshot; correctness beats byte identity.
        _snapshot_database(database_path, temporary_copy)
    stamp = utc_now().strftime("%Y%m%d-%H%M%S")
    final_copy = database_path.with_name(
        f"{database_path.name}{PRE_RESTORE_SUFFIX}-{stamp}.bak"
    )
    os.replace(temporary_copy, final_copy)
    return final_copy


def restore_backup(
    archive_path: Path | str,
    database_path: Path | str,
    *,
    keep_previous: bool = True,
    before_replace: Callable[[], None] | None = None,
) -> RestoreReport:
    """Restore ``archive_path`` into ``database_path`` after full validation.

    The archive is validated first; its payload is then staged as a temporary
    file *inside the target directory* (same filesystem, so ``os.replace`` is
    atomic), re-verified there, and only then swapped in. Any failure before
    the swap leaves the current database byte-identical; a failure after the
    swap restores the pre-restore copy.

    ``before_replace`` runs immediately before the swap (the API layer uses it
    to dispose the SQLAlchemy connection pool so no connection keeps pointing
    at the replaced file).
    """
    archive_path = Path(archive_path)
    database_path = Path(database_path)

    report = validate_archive(archive_path)
    if not report.valid or report.manifest is None:
        raise BackupValidationError(
            archive_path, report.problems or ["archive cannot be restored"]
        )
    manifest = report.manifest
    expected_schema_version = manifest["schema_version"]
    expected_counts = manifest.get("counts") or {}

    database_path.parent.mkdir(parents=True, exist_ok=True)
    staged_path = database_path.with_name(
        f".{database_path.name}.restore-{uuid.uuid4().hex}.tmp"
    )
    previous_copy: Path | None = None
    installed = False

    try:
        with zipfile.ZipFile(archive_path) as archive:
            staged_sha256, staged_size_bytes, extract_problems = _extract_payload(
                archive, staged_path
            )
        if extract_problems:
            raise BackupValidationError(archive_path, extract_problems)
        if (
            staged_sha256 != manifest["database"]["sha256"]
            or staged_size_bytes != manifest["database"]["size_bytes"]
        ):
            raise BackupValidationError(
                archive_path,
                ["staged copy does not match the checksum recorded in the manifest"],
            )

        staged_inspection = _inspect_database(
            staged_path,
            expected_schema_version=expected_schema_version,
            expected_counts=expected_counts,
        )
        if staged_inspection.problems:
            raise BackupValidationError(archive_path, staged_inspection.problems)

        if before_replace is not None:
            before_replace()

        if keep_previous and database_path.is_file():
            previous_copy = _copy_previous_database(database_path)

        _remove_sqlite_companions(database_path)
        os.replace(staged_path, database_path)
        installed = True

        post_inspection = _inspect_database(
            database_path,
            expected_schema_version=expected_schema_version,
            expected_counts=expected_counts,
        )
        if post_inspection.problems:
            raise BackupRestoreError(
                "restored database failed post-swap verification: "
                + "; ".join(post_inspection.problems)
            )
    except BaseException as exc:  # noqa: BLE001 - the rollback must be unconditional
        if installed:
            rollback_note = ""
            if previous_copy is not None:
                try:
                    _remove_sqlite_companions(database_path)
                    os.replace(previous_copy, database_path)
                    previous_copy = None
                    rollback_note = "previous database restored"
                except OSError as rollback_error:  # pragma: no cover - defensive
                    rollback_note = f"ROLLBACK FAILED: {rollback_error}"
            else:
                database_path.unlink(missing_ok=True)
                rollback_note = "previously absent database removed"
            if rollback_note:
                raise BackupRestoreError(
                    f"{exc}; {rollback_note}"
                ) from exc
        raise
    finally:
        staged_path.unlink(missing_ok=True)

    return RestoreReport(
        database_path=database_path,
        restored=True,
        database_sha256=staged_sha256 or "",
        database_size_bytes=staged_size_bytes,
        manifest=manifest,
        schema_version=expected_schema_version,
        counts=dict(expected_counts),
        previous_copy=previous_copy,
    )


# --- command line -----------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.services.backup_service",
        description="MediaVault backup/restore. Works offline; no network access.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    create_cmd = subparsers.add_parser("create", help="write a backup archive")
    create_cmd.add_argument("--database", required=True, type=Path)
    create_cmd.add_argument(
        "--output", type=Path, default=None, help="archive path (default: <db dir>/backups/…)"
    )
    create_cmd.add_argument("--note", default=None)

    list_cmd = subparsers.add_parser("list", help="list archives in a directory")
    list_cmd.add_argument("--directory", required=True, type=Path)

    validate_cmd = subparsers.add_parser("validate", help="validate an archive")
    validate_cmd.add_argument("archive", type=Path)

    restore_cmd = subparsers.add_parser("restore", help="restore an archive")
    restore_cmd.add_argument("archive", type=Path)
    restore_cmd.add_argument("--database", required=True, type=Path)
    restore_cmd.add_argument(
        "--confirm", action="store_true", help="required: the live database is replaced"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "create":
            output = args.output or (
                args.database.parent
                / "backups"
                / f"mediavault-{utc_now().strftime('%Y%m%d-%H%M%S')}.zip"
            )
            report = create_backup(args.database, output, note=args.note)
            print(f"archive: {report.archive_path}")
            print(f"archive_sha256: {report.archive_sha256}")
            print(f"database_sha256: {report.database_sha256}")
            print(f"schema_version: {report.manifest['schema_version']}")
            print(f"counts: {json.dumps(report.manifest['counts'], ensure_ascii=False)}")
            return 0

        if args.command == "list":
            archives = list_archives(args.directory)
            for item in archives:
                print(f"{item.name}\t{item.size_bytes}\t{format_timestamp(item.modified_at)}")
            print(f"total: {len(archives)}")
            return 0

        if args.command == "validate":
            report = validate_archive(args.archive)
            print("valid" if report.valid else "invalid")
            print(f"archive_sha256: {report.archive_sha256}")
            for problem in report.problems:
                print(f"- {problem}")
            return 0 if report.valid else 1

        if args.command == "restore":
            if not args.confirm:
                print(
                    "refusing to restore without --confirm: the live database is replaced",
                    file=sys.stderr,
                )
                return 2
            report = restore_backup(args.archive, args.database)
            print(f"restored: {report.database_path}")
            print(f"database_sha256: {report.database_sha256}")
            print(f"schema_version: {report.schema_version}")
            if report.previous_copy is not None:
                print(f"previous_database: {report.previous_copy}")
            return 0
    except BackupValidationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        for problem in exc.problems:
            print(f"- {problem}", file=sys.stderr)
        return 1
    except BackupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":  # pragma: no cover - exercised by the .bat scripts
    raise SystemExit(main())


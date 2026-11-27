"""Tests for the backup/restore service, its DTOs and the HTTP endpoints.

Every test works on its own temporary SQLite file (``tmp_path``) built by the
real Alembic migration; the developer database ``data/mediavault.db`` is never
read or written by this module.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services.backup_service import (
    BACKUP_FORMAT,
    BACKUP_FORMAT_VERSION,
    DATABASE_ENTRY_NAME,
    MANIFEST_ENTRY_NAME,
    BackupError,
    BackupRestoreError,
    BackupValidationError,
    create_backup,
    restore_backup,
    validate_archive,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]

# --- helpers ----------------------------------------------------------------


def _upgrade_head(db_path: Path) -> None:
    """Create the schema through the single documented path (Alembic)."""
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    command.upgrade(cfg, "head")


def _exec(db_path: Path, *statements: str) -> None:
    conn = sqlite3.connect(db_path)
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def _checkpoint(db_path: Path) -> None:
    """Fold the WAL back into the main file and drop the companion files."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        companion = db_path.with_name(db_path.name + suffix)
        companion.unlink(missing_ok=True)


SEED_STATEMENTS = (
    "INSERT INTO categories (code, name_ru, sort_order) VALUES ('game', 'Игры', 1)",
    "INSERT INTO categories (code, name_ru, sort_order) VALUES ('anime', 'Аниме', 2)",
    "INSERT INTO categories (code, name_ru, sort_order) VALUES ('movie', 'Фильмы', 4)",
    "INSERT INTO media_items (id, category_id, title_ru, created_at, updated_at)"
    " VALUES (1, 1, 'Тестовая игра', '2026-01-01 00:00:00', '2026-01-01 00:00:00')",
    "INSERT INTO user_library (media_id, status, is_favorite, personal_note, created_at, updated_at)"
    " VALUES (1, 'played', 1, 'любимая', '2026-01-01 00:00:00', '2026-01-01 00:00:00')",
    "UPDATE media_items SET updated_at = '2026-01-02 00:00:00' WHERE id = 1",
)


@pytest.fixture()
def vault(tmp_path: Path) -> Path:
    """A migrated, seeded, checkpointed throwaway database."""
    db_path = tmp_path / "mediavault.db"
    _upgrade_head(db_path)
    _exec(db_path, *SEED_STATEMENTS)
    _checkpoint(db_path)
    return db_path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_manifest(archive: Path) -> dict:
    with zipfile.ZipFile(archive) as zf:
        return json.loads(zf.read(MANIFEST_ENTRY_NAME).decode("utf-8"))


def _row_counts(db_path: Path) -> dict[str, int]:
    """Side-effect free counts: the connection is opened read-only."""
    uri = "file:" + db_path.as_posix() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("categories", "media_items", "user_library")
        }
    finally:
        conn.close()


def _row(db_path: Path, sql: str) -> tuple:
    uri = "file:" + db_path.as_posix() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        return conn.execute(sql).fetchone()
    finally:
        conn.close()


def _build_archive(path: Path, manifest: dict | None, members: dict[str, bytes]) -> Path:
    """Build a ZIP by hand so tests control every byte of the layout."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_STORED) as zf:
        if manifest is not None:
            zf.writestr(MANIFEST_ENTRY_NAME, json.dumps(manifest))
        for name, payload in members.items():
            zf.writestr(name, payload)
    return path


def _rebuild(archive: Path, target: Path, *, replacement: dict[str, bytes]) -> Path:
    """Copy a valid archive, replacing selected members byte for byte."""
    with zipfile.ZipFile(archive) as src:
        members = {info.filename: replacement.get(info.filename, src.read(info.filename))
                   for info in src.infolist()}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as dst:
        for name, payload in members.items():
            dst.writestr(name, payload)
    return target


# --- create: archive layout, manifest, checksum -----------------------------


def test_create_backup_writes_allowlisted_archive(vault: Path, tmp_path: Path) -> None:
    archive = tmp_path / "backup.zip"
    report = create_backup(vault, archive)

    assert archive.is_file() and archive.stat().st_size > 0
    with zipfile.ZipFile(archive) as zf:
        assert set(zf.namelist()) == {MANIFEST_ENTRY_NAME, DATABASE_ENTRY_NAME}
        payload = zf.read(DATABASE_ENTRY_NAME)

    manifest = report.manifest
    assert manifest["format"] == BACKUP_FORMAT == "mediavault-backup"
    assert manifest["format_version"] == BACKUP_FORMAT_VERSION == 1
    assert manifest["app_version"]
    assert manifest["schema_version"] == "0006_app_settings"
    assert manifest["created_at"].endswith("Z")
    assert manifest["secrets_included"] is False
    assert manifest["database"]["path"] == DATABASE_ENTRY_NAME
    assert manifest["database"]["size_bytes"] == len(payload)
    assert manifest["database"]["sha256"] == hashlib.sha256(payload).hexdigest()
    assert manifest["counts"] == {"categories": 3, "media_items": 1, "user_library": 1}

    # the report mirrors what is inside the archive
    assert report.archive_sha256 == _sha256(archive)
    assert report.database_sha256 == manifest["database"]["sha256"]
    assert _read_manifest(archive) == manifest


def test_create_backup_never_includes_secrets_or_sidecar_files(
    vault: Path, tmp_path: Path
) -> None:
    (tmp_path / ".env").write_text("MEDIAVAULT_SECRET=super-secret-token\n", encoding="utf-8")
    (tmp_path / "backend.log").write_text("log line\n", encoding="utf-8")
    (tmp_path / "mediavault.db-wal").write_bytes(b"stale wal")

    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)

    with zipfile.ZipFile(archive) as zf:
        assert set(zf.namelist()) == {MANIFEST_ENTRY_NAME, DATABASE_ENTRY_NAME}
        blob = zf.read(MANIFEST_ENTRY_NAME) + zf.read(DATABASE_ENTRY_NAME)
    assert b"super-secret-token" not in blob
    assert b"log line" not in blob


def test_create_backup_is_consistent_while_another_connection_writes(
    vault: Path, tmp_path: Path
) -> None:
    """The online-backup API must see committed rows of a live WAL writer."""
    writer = sqlite3.connect(vault)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute(
            "INSERT INTO media_items (id, category_id, title_ru, created_at, updated_at)"
            " VALUES (2, 2, 'Живая запись', '2026-02-02 00:00:00', '2026-02-02 00:00:00')"
        )
        writer.commit()

        archive = tmp_path / "backup.zip"
        report = create_backup(vault, archive)
    finally:
        writer.close()

    assert report.manifest["counts"]["media_items"] == 2
    restored = tmp_path / "restored.db"
    restore_backup(archive, restored)
    assert _row(restored, "SELECT title_ru FROM media_items WHERE id = 2") == ("Живая запись",)


def test_create_backup_rejects_missing_database(tmp_path: Path) -> None:
    with pytest.raises(BackupError):
        create_backup(tmp_path / "nope.db", tmp_path / "backup.zip")
    assert not (tmp_path / "nope.db").exists()
    assert not (tmp_path / "backup.zip").exists()


# --- validate: happy path and corrupt payloads ------------------------------


def test_validate_accepts_fresh_backup(vault: Path, tmp_path: Path) -> None:
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)

    report = validate_archive(archive)

    assert report.valid, report.problems
    assert report.problems == []
    assert report.archive_sha256 == _sha256(archive)
    assert report.schema_version == "0006_app_settings"
    assert report.counts == {"categories": 3, "media_items": 1, "user_library": 1}
    assert set(report.entries) == {MANIFEST_ENTRY_NAME, DATABASE_ENTRY_NAME}
    assert report.manifest is not None and report.manifest["format"] == BACKUP_FORMAT


def test_validate_rejects_payload_with_wrong_checksum(vault: Path, tmp_path: Path) -> None:
    """A same-size, CRC-valid but tampered payload must fail the SHA-256 check."""
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)
    with zipfile.ZipFile(archive) as zf:
        payload = bytearray(zf.read(DATABASE_ENTRY_NAME))
    payload[len(payload) // 2] ^= 0xFF  # same length: only the digest can catch it
    tampered = _rebuild(
        archive, tmp_path / "tampered.zip", replacement={DATABASE_ENTRY_NAME: bytes(payload)}
    )

    report = validate_archive(tampered)

    assert not report.valid
    assert any(problem.startswith("checksum mismatch") for problem in report.problems), (
        report.problems
    )
    assert report.database_sha256 != _read_manifest(archive)["database"]["sha256"]


def test_validate_rejects_payload_failing_crc(vault: Path, tmp_path: Path) -> None:
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)
    with zipfile.ZipFile(archive) as zf:
        manifest = json.loads(zf.read(MANIFEST_ENTRY_NAME))
        payload = zf.read(DATABASE_ENTRY_NAME)

    broken = _build_archive(
        tmp_path / "broken.zip", manifest, {DATABASE_ENTRY_NAME: payload}
    )
    raw = bytearray(broken.read_bytes())
    offset = raw.find(b"SQLite format 3\x00")
    assert offset > 0
    raw[offset + 64] ^= 0xFF
    broken.write_bytes(bytes(raw))

    report = validate_archive(broken)

    assert not report.valid
    assert any("crc" in problem.lower() or "corrupt" in problem.lower()
               for problem in report.problems), report.problems


def test_validate_rejects_non_zip_file(vault: Path, tmp_path: Path) -> None:
    bogus = tmp_path / "bogus.zip"
    bogus.write_bytes(b"this is not a zip archive")

    report = validate_archive(bogus)

    assert not report.valid
    assert any("zip" in problem.lower() for problem in report.problems), report.problems


def test_validate_rejects_archive_without_manifest(vault: Path, tmp_path: Path) -> None:
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)
    with zipfile.ZipFile(archive) as zf:
        payload = zf.read(DATABASE_ENTRY_NAME)

    stripped = _build_archive(tmp_path / "stripped.zip", None, {DATABASE_ENTRY_NAME: payload})
    report = validate_archive(stripped)

    assert not report.valid
    assert any("manifest" in problem.lower() for problem in report.problems), report.problems


def test_validate_rejects_payload_that_is_not_sqlite(vault: Path, tmp_path: Path) -> None:
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)
    manifest = _read_manifest(archive)
    garbage = b"\x00" * 4096
    manifest["database"]["size_bytes"] = len(garbage)
    manifest["database"]["sha256"] = hashlib.sha256(garbage).hexdigest()
    tampered = _build_archive(tmp_path / "garbage.zip", manifest, {DATABASE_ENTRY_NAME: garbage})

    report = validate_archive(tampered)

    assert not report.valid
    assert any("sqlite" in problem.lower() for problem in report.problems), report.problems


def test_validate_rejects_sqlite_payload_without_mediavault_schema(
    tmp_path: Path,
) -> None:
    other = tmp_path / "other.db"
    _exec(other, "CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
    _checkpoint(other)
    payload = other.read_bytes()
    manifest = {
        "format": BACKUP_FORMAT,
        "format_version": BACKUP_FORMAT_VERSION,
        "app_version": "1.0.0",
        "schema_version": "0001_initial_schema",
        "created_at": "2026-11-12T00:00:00Z",
        "database": {
            "path": DATABASE_ENTRY_NAME,
            "size_bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        },
        "counts": {},
        "secrets_included": False,
    }
    archive = _build_archive(tmp_path / "foreign.zip", manifest, {DATABASE_ENTRY_NAME: payload})

    report = validate_archive(archive)

    assert not report.valid
    assert any("table" in problem.lower() or "schema" in problem.lower()
               for problem in report.problems), report.problems


# --- validate: path traversal ------------------------------------------------

TRAVERSAL_MEMBERS = [
    "../evil.db",
    "/etc/passwd",
    "C:\\Windows\\evil.db",
    "C:/Windows/evil.db",
    "database/../../evil.db",
    "..\\..\\evil.db",
    "manifest.json/../../../evil.db",
]


@pytest.mark.parametrize("member", TRAVERSAL_MEMBERS)
def test_validate_rejects_path_traversal_members(
    vault: Path, tmp_path: Path, member: str
) -> None:
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)
    with zipfile.ZipFile(archive) as zf:
        manifest = json.loads(zf.read(MANIFEST_ENTRY_NAME))
        payload = zf.read(DATABASE_ENTRY_NAME)

    hostile = _build_archive(
        tmp_path / "hostile.zip",
        manifest,
        {DATABASE_ENTRY_NAME: payload, member: b"pwned"},
    )

    report = validate_archive(hostile)

    assert not report.valid
    assert any(problem.startswith("unsafe archive entry name")
               for problem in report.problems), report.problems
    # nothing was written outside the archive directory
    assert not (tmp_path.parent / "evil.db").exists()
    assert not (tmp_path / "evil.db").exists()


def test_restore_rejects_path_traversal_member_without_touching_database(
    vault: Path, tmp_path: Path
) -> None:
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)
    with zipfile.ZipFile(archive) as zf:
        manifest = json.loads(zf.read(MANIFEST_ENTRY_NAME))
        payload = zf.read(DATABASE_ENTRY_NAME)
    hostile = _build_archive(
        tmp_path / "hostile.zip",
        manifest,
        {DATABASE_ENTRY_NAME: payload, "../evil.db": b"pwned"},
    )
    before = _sha256(vault)
    before_counts = _row_counts(vault)

    with pytest.raises(BackupValidationError) as excinfo:
        restore_backup(hostile, vault)

    assert excinfo.value.problems
    assert _sha256(vault) == before
    assert _row_counts(vault) == before_counts
    assert not (tmp_path.parent / "evil.db").exists()


# --- restore -----------------------------------------------------------------


def test_restore_preserves_data(vault: Path, tmp_path: Path) -> None:
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)
    expected_counts = _row_counts(vault)

    _exec(
        vault,
        "DELETE FROM user_library",
        "UPDATE media_items SET title_ru = 'Изменено', updated_at = '2026-03-03 00:00:00'"
        " WHERE id = 1",
        "INSERT INTO media_items (id, category_id, title_ru, created_at, updated_at)"
        " VALUES (99, 1, 'Мусор', '2026-03-03 00:00:00', '2026-03-03 00:00:00')",
    )
    assert _row_counts(vault)["media_items"] == 2

    report = restore_backup(archive, vault)

    assert report.restored is True
    assert report.database_path == vault
    assert _row_counts(vault) == expected_counts
    assert _row(vault, "SELECT title_ru FROM media_items WHERE id = 1") == ("Тестовая игра",)
    assert _row(vault, "SELECT id FROM media_items WHERE id = 99") is None
    assert _row(
        vault, "SELECT status, is_favorite, personal_note FROM user_library WHERE media_id = 1"
    ) == ("played", 1, "любимая")
    assert report.schema_version == "0006_app_settings"
    assert report.database_sha256 == _sha256(vault)
    assert report.previous_copy is not None and report.previous_copy.is_file()
    assert not list(vault.parent.glob(".*restore*"))


def test_restore_into_new_location_creates_database(vault: Path, tmp_path: Path) -> None:
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)
    target = tmp_path / "fresh" / "mediavault.db"

    report = restore_backup(archive, target)

    assert target.is_file()
    assert report.previous_copy is None
    assert _row_counts(target) == {"categories": 3, "media_items": 1, "user_library": 1}


def test_failed_validation_does_not_replace_current_database(
    vault: Path, tmp_path: Path
) -> None:
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)
    corrupt = _rebuild(
        archive,
        tmp_path / "corrupt.zip",
        replacement={DATABASE_ENTRY_NAME: b"SQLite format 3\x00broken payload"},
    )
    before_sha = _sha256(vault)
    before_counts = _row_counts(vault)
    before_mtime = vault.stat().st_mtime_ns

    with pytest.raises(BackupValidationError) as excinfo:
        restore_backup(corrupt, vault)

    assert excinfo.value.problems
    assert _sha256(vault) == before_sha
    assert _row_counts(vault) == before_counts
    assert vault.stat().st_mtime_ns == before_mtime
    residue = [p.name for p in vault.parent.iterdir() if p.name.startswith(".")]
    assert residue == [], residue


def test_restore_rejects_unreadable_archive(vault: Path, tmp_path: Path) -> None:
    before_sha = _sha256(vault)
    with pytest.raises(BackupError):
        restore_backup(tmp_path / "missing.zip", vault)
    assert _sha256(vault) == before_sha


def test_restore_rolls_back_when_swap_verification_fails(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the swapped-in file cannot be verified, the previous db comes back."""
    archive = tmp_path / "backup.zip"
    create_backup(vault, archive)
    before_sha = _sha256(vault)

    from app.services import backup_service

    real_inspect = backup_service._inspect_database

    def flaky_inspect(path, **kwargs):
        # Only the inspection of the *live* database (after the swap) may fail.
        if Path(path) == vault:
            return ["simulated post-swap failure"]
        return real_inspect(path, **kwargs)

    monkeypatch.setattr(backup_service, "_inspect_database", flaky_inspect)

    with pytest.raises(BackupRestoreError):
        restore_backup(archive, vault)

    monkeypatch.undo()
    assert _sha256(vault) == before_sha
    assert _row_counts(vault) == {"categories": 3, "media_items": 1, "user_library": 1}


# --- HTTP endpoints ----------------------------------------------------------


@pytest.fixture()
def backups_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "backups"
    directory.mkdir()
    return directory


@pytest.fixture()
def api_client(vault: Path, backups_dir: Path) -> TestClient:
    from app.api import backup as backup_api

    app = FastAPI()
    app.include_router(backup_api.router, prefix="/api/v1")
    app.dependency_overrides[backup_api.get_database_path] = lambda: vault
    app.dependency_overrides[backup_api.get_backup_dir] = lambda: backups_dir
    with TestClient(app) as client:
        yield client


def _api_create(client: TestClient, **payload) -> dict:
    response = client.post("/api/v1/backup/create", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def test_api_create_validate_and_restore_roundtrip(vault: Path, api_client: TestClient) -> None:
    created = _api_create(api_client, note="перед экспериментами")
    assert created["manifest"]["format"] == BACKUP_FORMAT
    assert created["manifest"]["note"] == "перед экспериментами"
    name = created["name"]
    assert name.endswith(".zip")

    listing = api_client.get("/api/v1/backup")
    assert listing.status_code == 200
    assert [item["name"] for item in listing.json()["items"]] == [name]
    assert listing.json()["total"] == 1

    validated = api_client.post("/api/v1/backup/validate", json={"name": name})
    assert validated.status_code == 200, validated.text
    assert validated.json()["valid"] is True
    assert validated.json()["problems"] == []

    _exec(vault, "DELETE FROM user_library")
    assert _row_counts(vault)["user_library"] == 0

    restored = api_client.post(
        "/api/v1/backup/restore", json={"name": name, "confirm": True}
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["restored"] is True
    assert _row_counts(vault)["user_library"] == 1
    assert restored.json()["previous_copy"]


def test_api_restore_requires_explicit_confirmation(vault: Path, api_client: TestClient) -> None:
    name = _api_create(api_client)["name"]
    before_sha = _sha256(vault)

    response = api_client.post("/api/v1/backup/restore", json={"name": name})

    assert response.status_code == 422
    assert _sha256(vault) == before_sha


def test_api_restore_reports_validation_problems_and_keeps_db(
    vault: Path, api_client: TestClient, backups_dir: Path
) -> None:
    name = _api_create(api_client)["name"]
    archive = backups_dir / name
    with zipfile.ZipFile(archive) as zf:
        manifest = json.loads(zf.read(MANIFEST_ENTRY_NAME))
        payload = zf.read(DATABASE_ENTRY_NAME)
    _build_archive(
        archive,
        manifest,
        {DATABASE_ENTRY_NAME: payload, "../escape.db": b"pwned"},
    )
    before_sha = _sha256(vault)

    response = api_client.post("/api/v1/backup/restore", json={"name": name, "confirm": True})

    assert response.status_code == 422, response.text
    assert response.json()["detail"]["problems"]
    assert response.json()["detail"]["message"]
    assert _sha256(vault) == before_sha


def test_api_rejects_names_outside_backup_directory(api_client: TestClient) -> None:
    for name in ("../secret.zip", "..\\secret.zip", "/etc/passwd", "sub/dir.zip", "noext"):
        response = api_client.post("/api/v1/backup/validate", json={"name": name})
        assert response.status_code == 422, (name, response.text)


def test_api_validate_unknown_archive_returns_404(api_client: TestClient) -> None:
    response = api_client.post("/api/v1/backup/validate", json={"name": "nope.zip"})
    assert response.status_code == 404



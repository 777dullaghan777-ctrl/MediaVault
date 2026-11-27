"""Shared test fixtures.

The test database URL is set BEFORE ``app.main`` is imported so that the
application under test never touches the developer database.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

_TMP_DIR = Path(tempfile.mkdtemp(prefix="mediavault_tests_"))
os.environ["MEDIAVAULT_DATABASE_URL"] = f"sqlite:///{(_TMP_DIR / 'mediavault_test.db').as_posix()}"

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="session")
def client() -> TestClient:
    with TestClient(app) as test_client:
        yield test_client
    shutil.rmtree(_TMP_DIR, ignore_errors=True)

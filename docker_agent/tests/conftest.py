from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from evoke.app import create_app
from evoke.config import reset_settings_cache
from evoke.db import db


@pytest.fixture()
def temp_db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Provide an isolated temporary SQLite DB for each test."""
    db_file = tmp_path / "test_evoke.db"
    monkeypatch.setenv("EVOKE_DB_PATH", str(db_file))
    monkeypatch.setenv("BAND_UUID", "TEST-BAND-UUID")
    monkeypatch.setenv("BAND_AUTH_KEY", "00112233445566778899aabbccddeeff")
    reset_settings_cache()
    db.set_path(db_file)
    db.init_db()
    yield db_file
    reset_settings_cache()


@pytest.fixture()
def client(temp_db_path: Path) -> Iterator[TestClient]:
    """Create a FastAPI TestClient wired to an isolated temp SQLite DB."""
    app = create_app(db_path=temp_db_path, enable_scheduler=False)
    with TestClient(app) as tc:
        yield tc

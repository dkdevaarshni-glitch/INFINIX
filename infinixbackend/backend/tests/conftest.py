"""Shared pytest fixtures for SmartCanteen backend tests."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable

import pytest
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = BACKEND_DIR.parent
DATABASE_DIR = REPO_ROOT / "database"

if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(DATABASE_DIR) not in sys.path:
    sys.path.insert(0, str(DATABASE_DIR))


@pytest.fixture()
def test_db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Create an isolated seeded SQLite WAL database per test."""
    db_file = tmp_path / "test_smartcanteen.db"
    monkeypatch.setenv("SECRET_KEY", "test-secret-key-for-smartcanteen-suite-2026")
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("SCHEDULER_ENABLED", "false")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:5173")

    from app.config import get_settings
    from app.gemini.assistant_service import reset_rate_limiter

    get_settings.cache_clear()
    reset_rate_limiter()

    import seed  # type: ignore[import-not-found]

    seed.seed_database(db_file, include_demo_ready_order=False)
    return db_file


@pytest.fixture()
def client(test_db_path: Path) -> TestClient:
    """FastAPI TestClient backed by the isolated test database."""
    from app.main import create_app

    app = create_app()
    with TestClient(app) as tc:
        yield tc


@pytest.fixture()
def auth_headers(client: TestClient) -> Callable[[str, str], dict[str, str]]:
    """Helper returning Authorization header for a seeded user."""

    def _login(email: str, password: str = "demo123") -> dict[str, str]:
        resp = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert resp.status_code == 200, resp.text
        token = resp.json()["access_token"]
        return {"Authorization": f"Bearer {token}"}

    return _login

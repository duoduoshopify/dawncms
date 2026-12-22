"""Shared pytest fixtures for isolated in-memory / temp-dir DawnCMS v2 tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from dawncms.app import create_app
from dawncms.core.config import Settings

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def app_client(tmp_path: Path):
    settings = Settings(
        app_env="test",
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        themes_dir=REPO_ROOT / "themes",
        plugins_dir=REPO_ROOT / "plugins",
        upload_dir=tmp_path / "uploads",
        database_url=f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        session_secret="test-super-strong-secret-key-for-dawncms-v2-suite",
        admin_initial_password="AdminPassword123!",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        yield client

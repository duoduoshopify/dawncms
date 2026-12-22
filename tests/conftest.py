"""Shared pytest fixtures supporting real PostgreSQL (DAWN_TEST_DATABASE_URL) or isolated SQLite."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from dawncms.app import create_app
from dawncms.core.config import Settings
from dawncms.core.database import Database

REPO_ROOT = Path(__file__).resolve().parent.parent


def _reset_postgres_schema(database_url: str) -> None:
    async def _reset() -> None:
        db = Database(database_url)
        try:
            async with db.engine.begin() as conn:
                await conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
                await conn.execute(text("CREATE SCHEMA public"))
        finally:
            await db.dispose()

    asyncio.run(_reset())


def get_test_database_url(tmp_path: Path, sqlite_name: str = "test.db") -> str:
    pg_url = os.environ.get("DAWN_TEST_DATABASE_URL", "").strip()
    if pg_url:
        _reset_postgres_schema(pg_url)
        return pg_url
    return f"sqlite+aiosqlite:///{tmp_path / sqlite_name}"


@pytest.fixture()
def app_client(tmp_path: Path):
    db_url = get_test_database_url(tmp_path, "test.db")
    settings = Settings(
        app_env="test",
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        themes_dir=REPO_ROOT / "themes",
        plugins_dir=REPO_ROOT / "plugins",
        upload_dir=tmp_path / "uploads",
        database_url=db_url,
        session_secret="test-super-strong-secret-key-for-dawncms-v2-suite",
        admin_initial_password="AdminPassword123!",
    )
    app = create_app(settings=settings)
    with TestClient(app) as client:
        yield client

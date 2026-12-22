"""Tests for DawnCMS v1 (blog.db) -> v2 idempotent migrator (synthetic + real read-only v1 DB)."""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from dawncms.app import create_app
from dawncms.core.config import Settings
from dawncms.core.database import Database
from dawncms.migrator.v1_import import import_v1_database
from tests.conftest import get_test_database_url

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
REAL_V1_DB = Path("/var/www/blog_standalone/database/blog.db")


def _make_legacy_pbkdf2_hash(password: str, salt_hex: str = "0102030405060708090a0b0c0d0e0f10") -> str:
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 100_000).hex()
    return f"{salt_hex}${digest}"


def _build_synthetic_v1_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE admins (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            password_version INTEGER DEFAULT 1,
            is_initial INTEGER DEFAULT 0,
            email TEXT DEFAULT '',
            totp_secret TEXT DEFAULT '',
            totp_enabled INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            last_login_at TEXT DEFAULT ''
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            slug TEXT UNIQUE NOT NULL,
            description TEXT,
            sort_order INTEGER DEFAULT 0,
            is_series INTEGER DEFAULT 0
        );
        CREATE TABLE series (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            slug TEXT UNIQUE NOT NULL,
            description TEXT,
            sort_order INTEGER DEFAULT 0
        );
        CREATE TABLE tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE NOT NULL,
            slug TEXT UNIQUE NOT NULL
        );
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            content TEXT NOT NULL,
            category TEXT DEFAULT '未分类',
            author TEXT DEFAULT '站长',
            read_time TEXT DEFAULT '5分钟',
            keywords TEXT,
            cover_image TEXT,
            template TEXT DEFAULT 'default',
            visibility TEXT DEFAULT 'public',
            is_published INTEGER DEFAULT 0,
            view_count INTEGER DEFAULT 0,
            created_at TEXT,
            updated_at TEXT,
            scheduled_at TEXT DEFAULT '',
            series_id INTEGER DEFAULT 0,
            series_order INTEGER DEFAULT 0
        );
        CREATE TABLE post_tags (post_id INTEGER, tag_id INTEGER, PRIMARY KEY (post_id, tag_id));
        CREATE TABLE post_slug_redirects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            post_id INTEGER NOT NULL,
            old_slug TEXT UNIQUE NOT NULL,
            new_slug TEXT NOT NULL,
            is_active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE nav_links (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            location TEXT NOT NULL,
            label TEXT NOT NULL,
            url TEXT NOT NULL,
            sort_order INTEGER DEFAULT 0,
            is_active INTEGER DEFAULT 1,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE site_settings (key TEXT PRIMARY KEY, value TEXT DEFAULT '');
        """
    )
    conn.execute(
        "INSERT INTO admins (username, password_hash, email) VALUES (?, ?, ?)",
        ("legacy_owner", _make_legacy_pbkdf2_hash("OldV1Pass!2026"), "owner@example.com"),
    )
    conn.execute("INSERT INTO categories (name, slug, sort_order) VALUES ('独立站教程', 'tutorials', 1)")
    conn.execute("INSERT INTO series (name, slug) VALUES ('建站实战', 'build-guide')")
    conn.execute("INSERT INTO tags (name, slug) VALUES ('Python', 'python')")
    conn.execute(
        """
        INSERT INTO posts (slug, title, description, content, category, author, is_published, view_count, created_at, series_id, series_order)
        VALUES (?, ?, ?, ?, ?, ?, 1, 88, '2026-10-08 10:00:00', 1, 1)
        """,
        (
            "v1-migrated-post",
            "从 v1 迁移的深度文章",
            "测试迁移摘要",
            "## 章节一\n\n安全正文 <script>alert(1)</script> **加粗**",
            "独立站教程",
            "Owen",
        ),
    )
    conn.execute("INSERT INTO post_tags (post_id, tag_id) VALUES (1, 1)")
    conn.execute("INSERT INTO post_slug_redirects (post_id, old_slug, new_slug) VALUES (1, 'old-v1-slug', 'v1-migrated-post')")
    conn.execute("INSERT INTO nav_links (location, label, url, sort_order) VALUES ('header', '教程', '/tutorials', 1)")
    conn.execute("INSERT INTO site_settings (key, value) VALUES ('active_theme', 'owenboker')")
    conn.execute("INSERT INTO site_settings (key, value) VALUES ('site_name', 'Legacy Dawn Blog')")
    conn.commit()
    conn.close()


def test_v1_migrator_synthetic_idempotent_and_pbkdf2_upgrade(tmp_path: Path):
    v1_db = tmp_path / "v1_blog.db"
    _build_synthetic_v1_db(v1_db)

    v2_url = get_test_database_url(tmp_path, "v2.db")
    cfg = Settings(
        app_env="test",
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        themes_dir=REPO_ROOT / "themes",
        plugins_dir=REPO_ROOT / "plugins",
        upload_dir=tmp_path / "uploads",
        database_url=v2_url,
        session_secret="migrator-test-secret-key-0123456789abcdef",
    )

    async def _run_twice():
        db = Database(v2_url)
        try:
            r1 = await import_v1_database(v1_db, db, cfg)
            r2 = await import_v1_database(v1_db, db, cfg)
            return r1, r2
        finally:
            await db.dispose()

    r1, r2 = asyncio.run(_run_twice())
    assert r1.users == 1
    assert r1.categories == 1
    assert r1.series == 1
    assert r1.tags == 1
    assert r1.entries == 1
    assert r1.entry_tags == 1
    assert r1.redirects == 1
    assert r1.site_settings == 2

    # Second run is idempotent: no duplicate entries/categories/tags/redirects
    assert r2.entries == 0
    assert r2.categories == 0
    assert r2.tags == 0
    assert r2.redirects == 0

    # Boot v2 app on migrated DB: verify PBKDF2 login works & SSR renders sanitized HTML + 301 redirect
    app = create_app(settings=cfg)
    with TestClient(app) as client:
        login = client.post("/api/v1/auth/login", json={"username": "legacy_owner", "password": "OldV1Pass!2026"})
        assert login.status_code == 200
        assert login.json()["username"] == "legacy_owner"

        home = client.get("/")
        assert home.status_code == 200
        assert "从 v1 迁移的深度文章" in home.text

        detail = client.get("/tutorials/v1-migrated-post")
        assert detail.status_code == 200
        assert "安全正文" in detail.text
        assert "<script>alert(1)</script>" not in detail.text

        redir = client.get("/tutorials/old-v1-slug", follow_redirects=False)
        assert redir.status_code == 301
        assert redir.headers["location"] == "/tutorials/v1-migrated-post"


def test_v1_migrator_real_blog_db_readonly(tmp_path: Path):
    if not REAL_V1_DB.is_file():
        return

    v2_url = get_test_database_url(tmp_path, "v2_real.db")
    cfg = Settings(
        app_env="test",
        base_dir=tmp_path,
        data_dir=tmp_path / "data",
        themes_dir=REPO_ROOT / "themes",
        plugins_dir=REPO_ROOT / "plugins",
        upload_dir=tmp_path / "uploads",
        database_url=v2_url,
        session_secret="real-v1-migrator-test-secret-0123456789",
    )

    async def _migrate():
        db = Database(v2_url)
        try:
            return await import_v1_database(REAL_V1_DB, db, cfg)
        finally:
            await db.dispose()

    report = asyncio.run(_migrate())
    assert report.entries >= 20
    assert report.categories >= 5
    assert report.tags >= 5
    assert report.site_settings >= 50

    app = create_app(settings=cfg)
    with TestClient(app) as client:
        home = client.get("/")
        assert home.status_code == 200
        api_list = client.get("/api/v1/public/entries?per_page=20")
        assert api_list.status_code == 200
        assert api_list.json()["total"] >= 1

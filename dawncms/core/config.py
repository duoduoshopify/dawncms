"""Strongly-typed application configuration with unified secret management."""

from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_WEAK_SECRETS = {"", "please-change-me", "dawncms-secret-change-me", "change-me"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="DAWN_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    host: str = "0.0.0.0"
    port: int = 5020

    # Site defaults
    site_name: str = "DawnCMS"
    site_tagline: str = "轻量、可扩展、面向商业化的现代 Python CMS"
    site_base_url: str = "http://localhost:5020"
    default_author: str = "站长"

    # Paths
    base_dir: Path = Field(default_factory=lambda: Path.cwd())
    data_dir: Path = Field(default_factory=lambda: Path.cwd() / "data")
    themes_dir: Path = Field(default_factory=lambda: Path.cwd() / "themes")
    plugins_dir: Path = Field(default_factory=lambda: Path.cwd() / "plugins")
    upload_dir: Path = Field(default_factory=lambda: Path.cwd() / "data" / "uploads")

    # Security
    session_secret: str = ""
    admin_initial_password: str = "change-me-now"
    trusted_proxies: str = "127.0.0.1,::1"
    session_cookie_name: str = "dawn_session"
    session_days: int = 7
    session_remember_days: int = 30

    # Infrastructure adapters (PostgreSQL 16+ by default)
    database_url: str = "postgresql+asyncpg://dawncms:dawncms@localhost:5432/dawncms"
    cache_url: str = "memory"
    storage_backend: str = "local"

    # S3 optional settings
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_public_base_url: str = ""
    s3_region: str = "auto"

    # SMTP optional settings
    smtp_server: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""

    @field_validator("site_base_url")
    @classmethod
    def _strip_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @field_validator("database_url")
    @classmethod
    def _normalize_database_url(cls, v: str) -> str:
        raw = (v or "").strip()
        if raw.startswith("postgres://"):
            return "postgresql+asyncpg://" + raw[len("postgres://"):]
        if raw.startswith("postgresql://"):
            return "postgresql+asyncpg://" + raw[len("postgresql://"):]
        return raw

    @property
    def site_host(self) -> str:
        return (urlparse(self.site_base_url).netloc or "").lower()

    @property
    def https_only(self) -> bool:
        return self.site_base_url.startswith("https://")

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_server and self.smtp_user and self.smtp_password)

    @property
    def trusted_proxy_set(self) -> set[str]:
        return {p.strip() for p in self.trusted_proxies.split(",") if p.strip()}

    def resolved_session_secret(self) -> str:
        """Return configured secret or lazily persist a strong random key to data/.sesskey.

        Both session cookies AND theme preview HMAC signatures use this single source of truth.
        """
        raw = (self.session_secret or "").strip()
        if raw and raw not in _WEAK_SECRETS:
            return raw
        self.data_dir.mkdir(parents=True, exist_ok=True)
        key_file = self.data_dir / ".sesskey"
        if key_file.is_file():
            existing = key_file.read_text(encoding="utf-8").strip()
            if len(existing) >= 32:
                return existing
        generated = secrets.token_urlsafe(48)
        key_file.write_text(generated, encoding="utf-8")
        try:
            key_file.chmod(0o600)
        except OSError:
            pass
        return generated


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()

"""Declarative plugin.json manifest model."""

from __future__ import annotations

from pydantic import BaseModel, Field

PLUGIN_API_VERSION = 2


class PluginManifest(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_\-]{1,40}$")
    name: str
    version: str = "1.0.0"
    description: str = ""
    author: str = "DawnCMS"
    api_version: int = PLUGIN_API_VERSION
    entry_point: str = "plugin.py"
    icon: str = "🧩"
    pro: bool = False
    permissions: list[str] = Field(default_factory=list)
    dependencies: list[str] = Field(default_factory=list)

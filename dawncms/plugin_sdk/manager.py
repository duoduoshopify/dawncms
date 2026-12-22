"""PluginManager: manifest discovery, API compatibility checks, Schema UI registry, zero sys.path mutation."""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import APIRouter, FastAPI

from dawncms.core.logging import get_logger
from dawncms.plugin_sdk.context import PluginContext
from dawncms.plugin_sdk.manifest import PLUGIN_API_VERSION, PluginManifest
from dawncms.plugin_sdk.ui_schema import AdminPageSchema

if TYPE_CHECKING:
    from dawncms.core.deps import AppContainer

log = get_logger("dawncms.plugins")


@dataclass
class LoadedPlugin:
    manifest: PluginManifest
    path: Path
    status: str = "ok"  # ok | disabled | error
    error: str = ""
    admin_schema: AdminPageSchema | None = None


class PluginManager:
    def __init__(self, plugin_dirs: list[Path], container: AppContainer, app: FastAPI) -> None:
        self.plugin_dirs = [d for d in plugin_dirs if d]
        self.container = container
        self.app = app
        self.loaded: dict[str, LoadedPlugin] = {}
        self.admin_schemas: dict[str, AdminPageSchema] = {}

    def discover_and_load(self, disabled_ids: set[str] | None = None) -> list[LoadedPlugin]:
        disabled = disabled_ids or set()
        for base in self.plugin_dirs:
            if not base.is_dir():
                continue
            for child in sorted(base.iterdir()):
                mf = child / "plugin.json"
                if not child.is_dir() or child.name.startswith("_") or not mf.is_file():
                    continue
                self._load_one(child, mf, disabled)
        return list(self.loaded.values())

    def _load_one(self, child: Path, manifest_file: Path, disabled: set[str]) -> None:
        try:
            manifest = PluginManifest.model_validate(json.loads(manifest_file.read_text(encoding="utf-8")))
        except Exception as exc:
            log.error("plugin.invalid_manifest", dir=str(child), error=str(exc))
            return

        if manifest.id in self.loaded:
            return

        if manifest.id in disabled:
            self.loaded[manifest.id] = LoadedPlugin(manifest=manifest, path=child, status="disabled")
            return

        if manifest.api_version != PLUGIN_API_VERSION:
            self.loaded[manifest.id] = LoadedPlugin(
                manifest=manifest,
                path=child,
                status="error",
                error=f"Incompatible api_version {manifest.api_version} (core expects {PLUGIN_API_VERSION})",
            )
            return

        entry_file = child / manifest.entry_point
        if not entry_file.is_file():
            self.loaded[manifest.id] = LoadedPlugin(manifest=manifest, path=child, status="error", error=f"Missing {manifest.entry_point}")
            return

        try:
            mod_name = f"dawncms_plugin_{manifest.id.replace('-', '_')}"
            existing = sys.modules.get(mod_name)
            if existing is not None and getattr(existing, "__file__", None) == str(entry_file.resolve()):
                module = existing
            else:
                spec = importlib.util.spec_from_file_location(mod_name, str(entry_file.resolve()))
                if not spec or not spec.loader:
                    raise RuntimeError("Could not build module spec")
                module = importlib.util.module_from_spec(spec)
                sys.modules[mod_name] = module
                spec.loader.exec_module(module)

            record = LoadedPlugin(manifest=manifest, path=child, status="ok")

            def _reg_page(schema: AdminPageSchema) -> None:
                record.admin_schema = schema
                self.admin_schemas[manifest.id] = schema

            def _mount(router: APIRouter) -> None:
                self.app.include_router(router)

            def _add_mw(middleware_cls: type, **kwargs) -> None:
                self.app.add_middleware(middleware_cls, **kwargs)

            ctx = PluginContext(manifest, self.container, _reg_page, _mount, _add_mw)
            if hasattr(module, "setup"):
                module.setup(ctx)

            self.loaded[manifest.id] = record
            log.info("plugin.loaded", plugin_id=manifest.id, version=manifest.version, pro=manifest.pro)
        except Exception as exc:
            log.exception("plugin.load_failed", plugin_id=manifest.id)
            self.loaded[manifest.id] = LoadedPlugin(manifest=manifest, path=child, status="error", error=str(exc))

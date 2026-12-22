"""PluginContext: controlled facade injected into every plugin's setup(ctx)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.ai_gateway import AIConfig, AIGateway
from dawncms.core.cache import CacheBackend
from dawncms.core.config import Settings
from dawncms.core.database import Database
from dawncms.core.events import DomainEvent, EventBus
from dawncms.core.hooks import HookRegistry
from dawncms.core.queue import TaskQueue
from dawncms.core.storage import StorageBackend
from dawncms.modules.site.service import SiteService
from dawncms.plugin_sdk.manifest import PluginManifest
from dawncms.plugin_sdk.ui_schema import AdminPageSchema

if TYPE_CHECKING:
    from dawncms.core.deps import AppContainer


class PluginContext:
    """Plugins talk to core ONLY through this typed context (never raw sqlite3 or cross-plugin tables)."""

    def __init__(
        self,
        manifest: PluginManifest,
        container: AppContainer,
        register_page: Callable[[AdminPageSchema], None],
        mount_router: Callable[[APIRouter], None],
        add_middleware: Callable[..., None] | None = None,
    ) -> None:
        self.manifest = manifest
        self._container = container
        self._register_page = register_page
        self._mount_router = mount_router
        self._add_middleware = add_middleware

    @property
    def plugin_id(self) -> str:
        return self.manifest.id

    @property
    def db(self) -> Database:
        return self._container.db

    @property
    def settings(self) -> Settings:
        return self._container.settings

    @property
    def cache(self) -> CacheBackend:
        return self._container.cache

    @property
    def storage(self) -> StorageBackend:
        return self._container.storage

    @property
    def queue(self) -> TaskQueue:
        return self._container.queue

    @property
    def events(self) -> EventBus:
        return self._container.events

    @property
    def hooks(self) -> HookRegistry:
        return self._container.hooks

    @property
    def ai(self) -> AIGateway:
        return self._container.ai

    def on_event(self, event_type: type[DomainEvent], handler: Callable[[Any], Any]) -> None:
        self._container.events.subscribe(event_type, handler)

    def register_hook(self, name: str, func: Callable[..., Any], *, priority: int = 100) -> None:
        self._container.hooks.register(name, func, priority=priority, owner=self.plugin_id)

    def register_admin_schema(self, schema: AdminPageSchema) -> None:
        self._register_page(schema)

    def include_router(self, router: APIRouter) -> None:
        self._mount_router(router)

    def add_middleware(self, middleware_cls: type, **kwargs: Any) -> None:
        if self._add_middleware:
            self._add_middleware(middleware_cls, **kwargs)

    def setting_key(self, name: str) -> str:
        return f"plugin:{self.plugin_id}:{name}"

    async def get_plugin_settings(self, db: AsyncSession, site_id: int = 1) -> dict[str, str]:
        """Read all persisted settings for this plugin (stripped of the 'plugin:{id}:' prefix)."""
        svc = SiteService(db, self.cache, self.settings)
        all_cfg = await svc.get_all_settings(site_id=site_id)
        prefix = f"plugin:{self.plugin_id}:"
        return {k[len(prefix) :]: v for k, v in all_cfg.items() if k.startswith(prefix)}

    async def get_ai_config(self, db: AsyncSession, site_id: int = 1) -> AIConfig:
        """Load platform-level AI Gateway credentials configured in site_settings."""
        svc = SiteService(db, self.cache, self.settings)
        all_cfg = await svc.get_all_settings(site_id=site_id)
        return AIConfig(
            provider=all_cfg.get("ai:provider", ""),
            base_url=all_cfg.get("ai:base_url", ""),
            api_key=all_cfg.get("ai:api_key", ""),
            model=all_cfg.get("ai:model", ""),
        )

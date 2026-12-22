"""Application Service Container & FastAPI dependency helpers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.ai_gateway import AIGateway
from dawncms.core.cache import CacheBackend
from dawncms.core.config import Settings
from dawncms.core.database import Database
from dawncms.core.events import EventBus
from dawncms.core.hooks import HookRegistry
from dawncms.core.queue import TaskQueue
from dawncms.core.security.rate_limit import RateLimiter
from dawncms.core.storage import StorageBackend

if TYPE_CHECKING:
    from dawncms.modules.theme.loader import ThemeRegistry
    from dawncms.plugin_sdk.manager import PluginManager


@dataclass
class AppContainer:
    settings: Settings
    db: Database
    cache: CacheBackend
    storage: StorageBackend
    queue: TaskQueue
    events: EventBus
    hooks: HookRegistry
    ai: AIGateway
    rate_limiter: RateLimiter
    themes: ThemeRegistry | None = None
    plugins: PluginManager | None = None
    view_buffer: dict[int, int] = field(default_factory=dict)


def get_container(request: Request) -> AppContainer:
    return request.app.state.container


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    container: AppContainer = request.app.state.container
    async for session in container.db.session():
        yield session

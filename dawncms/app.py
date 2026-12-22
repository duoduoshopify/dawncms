"""FastAPI Application Factory (multi-worker safe & Open-Core extensible)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from starlette.middleware.sessions import SessionMiddleware

from dawncms import __version__
from dawncms.core.ai_gateway import AIGateway
from dawncms.core.cache import build_cache
from dawncms.core.config import Settings, get_settings
from dawncms.core.database import Database
from dawncms.core.deps import AppContainer
from dawncms.core.events import EventBus
from dawncms.core.hooks import HookRegistry
from dawncms.core.logging import get_logger, setup_logging
from dawncms.core.queue import InProcessQueue
from dawncms.core.security.rate_limit import RateLimiter
from dawncms.core.storage import LocalStorage
from dawncms.modules.content.router import router as content_router
from dawncms.modules.content.service import ContentService
from dawncms.modules.identity.router import router as identity_router
from dawncms.modules.identity.service import IdentityService
from dawncms.modules.media.router import router as media_router
from dawncms.modules.site.router import router as site_router
from dawncms.modules.site.service import SiteService
from dawncms.modules.theme.loader import ThemeRegistry
from dawncms.modules.theme.router import router as theme_router
from dawncms.plugin_sdk.manager import PluginManager
from dawncms.plugin_sdk.router import router as plugin_router

# Ensure all ORM models are registered on Base.metadata
import dawncms.modules.site.models  # noqa: F401
import dawncms.modules.identity.models  # noqa: F401
import dawncms.modules.content.models  # noqa: F401
import dawncms.modules.media.models  # noqa: F401

log = get_logger("dawncms.app")


def create_app(
    settings: Settings | None = None,
    *,
    extra_theme_dirs: list[Path] | None = None,
    extra_plugin_dirs: list[Path] | None = None,
    admin_spa_dir: Path | None = None,
    enable_htmx_admin: bool = True,
) -> FastAPI:
    """Create a configured DawnCMS FastAPI app.

    - Open-Source Community Edition uses default `enable_htmx_admin=True`.
    - Commercial Pro Edition (`dawncms-pro`) calls `create_app(admin_spa_dir=..., extra_plugin_dirs=..., extra_theme_dirs=..., enable_htmx_admin=False)`
      to mount the embedded React SPA + Pro plugins + Pro themes cleanly on top of this core.
    """
    cfg = settings or get_settings()
    setup_logging(cfg.app_env)
    secret = cfg.resolved_session_secret()

    db = Database(cfg.database_url)
    cache = build_cache(cfg.cache_url)
    storage = LocalStorage(cfg.upload_dir, url_prefix="/uploads")
    queue = InProcessQueue()
    events = EventBus()
    hooks = HookRegistry()
    ai = AIGateway()
    rate_limiter = RateLimiter(cache)

    theme_dirs = [cfg.themes_dir] + list(extra_theme_dirs or [])
    themes = ThemeRegistry(theme_dirs=theme_dirs, custom_dir=cfg.themes_dir / "custom", signing_secret=secret)

    container = AppContainer(
        settings=cfg,
        db=db,
        cache=cache,
        storage=storage,
        queue=queue,
        events=events,
        hooks=hooks,
        ai=ai,
        rate_limiter=rate_limiter,
        themes=themes,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await db.create_all()
        async with db.session_factory() as sess:
            site_svc = SiteService(sess, cache, cfg)
            await site_svc.ensure_default_site()
            id_svc = IdentityService(sess, cfg)
            await id_svc.seed_initial_owner()
            content_svc = ContentService(sess, cache, events)
            await content_svc.ensure_default_taxonomy()

        await queue.start()

        async def _flush_views_loop() -> None:
            while True:
                await asyncio.sleep(30)
                if container.view_buffer:
                    snapshot = dict(container.view_buffer)
                    container.view_buffer.clear()
                    async with db.session_factory() as sess:
                        await ContentService(sess, cache, events).flush_view_counts(snapshot)

        flush_task = asyncio.create_task(_flush_views_loop(), name="dawncms-view-flusher")
        log.info("dawncms.started", version=__version__, env=cfg.app_env, admin_mode="spa" if admin_spa_dir else "htmx")
        try:
            yield
        finally:
            flush_task.cancel()
            if container.view_buffer:
                snapshot = dict(container.view_buffer)
                container.view_buffer.clear()
                async with db.session_factory() as sess:
                    await ContentService(sess, cache, events).flush_view_counts(snapshot)
            await queue.stop()
            await cache.close()
            await db.dispose()

    app = FastAPI(
        title="DawnCMS v2 API",
        version=__version__,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.state.container = container

    app.add_middleware(
        SessionMiddleware,
        secret_key=secret,
        session_cookie=cfg.session_cookie_name,
        max_age=cfg.session_remember_days * 86400,
        same_site="lax",
        https_only=cfg.https_only,
    )

    @app.get("/healthz", tags=["system"])
    async def healthz():
        return {"status": "ok", "version": __version__, "edition": "pro" if admin_spa_dir else "community"}

    # 1. Core Headless & Admin REST APIs
    app.include_router(identity_router)
    app.include_router(site_router)
    app.include_router(content_router)
    app.include_router(media_router)
    app.include_router(theme_router)
    app.include_router(plugin_router)

    # 2. Discover & mount Plugins (Community + optional Pro plugin directories)
    plugin_dirs = [cfg.plugins_dir] + list(extra_plugin_dirs or [])
    plugin_manager = PluginManager(plugin_dirs=plugin_dirs, container=container, app=app)
    plugin_manager.discover_and_load()
    container.plugins = plugin_manager

    # 3. Admin UI: either Embedded Pro SPA OR Community HTMX Admin
    if admin_spa_dir and admin_spa_dir.is_dir():
        _mount_embedded_spa(app, admin_spa_dir)
    elif enable_htmx_admin:
        from dawncms.admin_htmx.router import router as htmx_admin_router
        app.include_router(htmx_admin_router)

    # 4. Static brand logo fallback
    _logo_path = Path(__file__).parent / "admin_htmx" / "static" / "logo.svg"

    @app.get("/static/logo.svg", include_in_schema=False)
    async def serve_logo():
        if _logo_path.is_file():
            return FileResponse(str(_logo_path), media_type="image/svg+xml")
        raise HTTPException(status_code=404)

    # 5. Front-end SSR Theme routes (registered last because of /{cat_slug}/{slug} catch-all)
    from dawncms.web.routes import router as web_router
    app.include_router(web_router)

    return app


def _mount_embedded_spa(app: FastAPI, dist_dir: Path) -> None:
    """Serve built Vite SPA assets at /dadmin without requiring Node.js at runtime."""
    resolved_dist = dist_dir.resolve()
    index_html = resolved_dist / "index.html"

    @app.get("/dadmin", include_in_schema=False)
    @app.get("/dadmin/{spa_path:path}", include_in_schema=False)
    async def serve_pro_spa(spa_path: str = ""):
        if spa_path:
            candidate = (resolved_dist / spa_path).resolve()
            if candidate.is_relative_to(resolved_dist) and candidate.is_file():
                return FileResponse(str(candidate), headers={"Cache-Control": "public, max-age=604800"})
        if not index_html.is_file():
            raise HTTPException(status_code=503, detail="Admin SPA dist/index.html not built yet")
        return FileResponse(str(index_html), headers={"Cache-Control": "no-cache"})

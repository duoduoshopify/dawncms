"""SiteService: batch-cached site settings, navigation, and multi-site bootstrap."""

from __future__ import annotations

import re
import secrets

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.cache import CacheBackend
from dawncms.core.config import Settings
from dawncms.modules.site.models import NavLink, NewsletterSubscriber, Site, SiteSetting

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


class SiteService:
    SETTINGS_TTL = 120
    NAV_TTL = 120

    def __init__(self, db: AsyncSession, cache: CacheBackend, settings: Settings) -> None:
        self.db = db
        self.cache = cache
        self.settings = settings

    async def ensure_default_site(self) -> Site:
        site = await self.db.get(Site, 1)
        if not site:
            site = Site(
                id=1,
                slug="default",
                name=self.settings.site_name,
                tagline=self.settings.site_tagline,
                domain=self.settings.site_host,
                is_active=True,
            )
            self.db.add(site)
            await self.db.flush()
            if self.db.bind and self.db.bind.dialect.name == "postgresql":
                await self.db.execute(
                    text("SELECT setval(pg_get_serial_sequence('sites', 'id'), COALESCE((SELECT MAX(id) FROM sites), 1))")
                )

        existing_nav = (await self.db.execute(select(NavLink.id).where(NavLink.site_id == 1).limit(1))).first()
        if not existing_nav:
            for loc, label, url, order in [
                ("header", "首页", "/", 1),
                ("header", "关于", "/about", 2),
                ("footer", "关于", "/about", 1),
                ("footer", "RSS 订阅", "/feed.xml", 2),
            ]:
                self.db.add(NavLink(site_id=1, location=loc, label=label, url=url, sort_order=order))
        await self.db.commit()
        return site

    async def get_all_settings(self, site_id: int = 1) -> dict[str, str]:
        """Load all settings for a site in ONE query with cache (eliminates N+1 sqlite opens)."""
        cache_key = f"site:{site_id}:settings"
        cached = await self.cache.get(cache_key)
        if cached is not None:
            return dict(cached)

        rows = (
            await self.db.execute(select(SiteSetting.key, SiteSetting.value).where(SiteSetting.site_id == site_id))
        ).all()
        result = {k: v for k, v in rows}
        await self.cache.set(cache_key, result, ttl=self.SETTINGS_TTL)
        return dict(result)

    async def get_setting(self, key: str, default: str = "", site_id: int = 1) -> str:
        all_settings = await self.get_all_settings(site_id)
        val = all_settings.get(key)
        return val if val not in (None, "") else default

    async def set_settings(self, updates: dict[str, str], site_id: int = 1) -> dict[str, str]:
        if not updates:
            return await self.get_all_settings(site_id)
        existing_rows = (
            await self.db.execute(
                select(SiteSetting).where(SiteSetting.site_id == site_id, SiteSetting.key.in_(list(updates.keys())))
            )
        ).scalars().all()
        existing_map = {r.key: r for r in existing_rows}

        for k, v in updates.items():
            if k in existing_map:
                existing_map[k].value = str(v)
            else:
                self.db.add(SiteSetting(site_id=site_id, key=k, value=str(v)))

        await self.db.commit()
        await self.cache.delete(f"site:{site_id}:settings")
        return await self.get_all_settings(site_id)

    async def delete_settings_by_prefix(self, prefix: str, site_id: int = 1) -> int:
        res = await self.db.execute(
            delete(SiteSetting).where(SiteSetting.site_id == site_id, SiteSetting.key.like(f"{prefix}%"))
        )
        await self.db.commit()
        await self.cache.delete(f"site:{site_id}:settings")
        return int(res.rowcount or 0)

    async def get_nav_links(self, location: str | None = None, *, active_only: bool = True, site_id: int = 1) -> list[dict]:
        cache_key = f"site:{site_id}:nav:{location or 'all'}:{int(active_only)}"
        cached = await self.cache.get(cache_key)
        if cached is not None:
            return list(cached)

        stmt = select(NavLink).where(NavLink.site_id == site_id)
        if location:
            stmt = stmt.where(NavLink.location == location)
        if active_only:
            stmt = stmt.where(NavLink.is_active.is_(True))
        stmt = stmt.order_by(NavLink.sort_order.asc(), NavLink.id.asc())

        rows = (await self.db.execute(stmt)).scalars().all()
        items = [
            {
                "id": r.id,
                "location": r.location,
                "label": r.label,
                "url": r.url,
                "sort_order": r.sort_order,
                "is_active": r.is_active,
            }
            for r in rows
        ]
        await self.cache.set(cache_key, items, ttl=self.NAV_TTL)
        return list(items)

    async def create_nav_link(self, location: str, label: str, url: str, sort_order: int = 0, is_active: bool = True, site_id: int = 1) -> NavLink:
        link = NavLink(site_id=site_id, location=location, label=label.strip(), url=url.strip(), sort_order=sort_order, is_active=is_active)
        self.db.add(link)
        await self.db.commit()
        await self.db.refresh(link)
        await self.cache.delete_prefix(f"site:{site_id}:nav:")
        return link

    async def delete_nav_link(self, link_id: int, site_id: int = 1) -> bool:
        res = await self.db.execute(delete(NavLink).where(NavLink.id == link_id, NavLink.site_id == site_id))
        await self.db.commit()
        await self.cache.delete_prefix(f"site:{site_id}:nav:")
        return bool(res.rowcount)

    async def subscribe_newsletter(self, email: str, site_id: int = 1) -> tuple[bool, str]:
        clean = (email or "").strip().lower()
        if not _EMAIL_RE.match(clean):
            return False, "Invalid email format"
        existing = (
            await self.db.execute(
                select(NewsletterSubscriber).where(NewsletterSubscriber.site_id == site_id, NewsletterSubscriber.email == clean)
            )
        ).scalar_one_or_none()
        if existing:
            existing.is_active = True
        else:
            self.db.add(NewsletterSubscriber(site_id=site_id, email=clean, token=secrets.token_urlsafe(24), is_active=True))
        await self.db.commit()
        return True, "Subscribed"

    async def unsubscribe_newsletter(self, token: str) -> bool:
        sub = (
            await self.db.execute(select(NewsletterSubscriber).where(NewsletterSubscriber.token == token))
        ).scalar_one_or_none()
        if not sub:
            return False
        sub.is_active = False
        await self.db.commit()
        return True

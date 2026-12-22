"""ContentRepository: SQL-level pagination, column projection, zero N+1 queries."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer, selectinload

from dawncms.modules.content.models import Category, Entry, EntryRevision, Series, SlugRedirect, Tag


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ContentRepository:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    def _live_filter(self, stmt, *, include_admin: bool = False):
        if include_admin:
            return stmt.where(Entry.status.in_(("published", "scheduled")))
        now = _utcnow()
        return stmt.where(
            Entry.visibility.in_(("public", "member")),
            or_(
                Entry.status == "published",
                (Entry.status == "scheduled") & (Entry.scheduled_at.is_not(None)) & (Entry.scheduled_at <= now),
            ),
        )

    async def list_entries_paginated(
        self,
        *,
        site_id: int = 1,
        page: int = 1,
        per_page: int = 12,
        content_type: str | None = "post",
        category_slug: str | None = None,
        tag_slug: str | None = None,
        series_slug: str | None = None,
        author_name: str | None = None,
        search_q: str | None = None,
        status: str | None = None,
        live_only: bool = True,
        include_admin: bool = False,
        sort_asc: bool = False,
    ) -> tuple[list[Entry], int]:
        """Paginate entries directly in SQL and DEFER heavy content_md/content_html columns."""
        page = max(1, page)
        per_page = max(1, min(per_page, 100))

        base = select(Entry).where(Entry.site_id == site_id)
        if content_type:
            base = base.where(Entry.content_type == content_type)
        if live_only:
            base = self._live_filter(base, include_admin=include_admin)
        elif status:
            base = base.where(Entry.status == status)

        if category_slug:
            base = base.join(Category, Entry.category_id == Category.id).where(Category.slug == category_slug)
        if tag_slug:
            base = base.join(Entry.tags).where(Tag.slug == tag_slug)
        if series_slug:
            base = base.join(Series, Entry.series_id == Series.id).where(Series.slug == series_slug)
        if author_name:
            base = base.where(Entry.author_name == author_name)
        if search_q:
            like = f"%{search_q.strip()}%"
            base = base.where(
                or_(Entry.title.ilike(like), Entry.description.ilike(like), Entry.slug.ilike(like), Entry.keywords.ilike(like))
            )

        count_stmt = select(func.count()).select_from(base.subquery())
        total = int((await self.db.execute(count_stmt)).scalar_one() or 0)

        order_col = Entry.series_order.asc() if series_slug else (
            Entry.created_at.asc() if sort_asc else Entry.created_at.desc()
        )
        items_stmt = (
            base.options(
                defer(Entry.content_md),
                defer(Entry.content_html),
                defer(Entry.toc_json),
                selectinload(Entry.category),
                selectinload(Entry.tags),
            )
            .order_by(order_col, Entry.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        rows = list((await self.db.execute(items_stmt)).scalars().unique().all())
        return rows, total

    async def get_by_slug(self, slug: str, *, site_id: int = 1) -> Entry | None:
        stmt = (
            select(Entry)
            .options(selectinload(Entry.category), selectinload(Entry.tags), selectinload(Entry.series))
            .where(Entry.site_id == site_id, Entry.slug == slug)
        )
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def get_by_id(self, entry_id: int, *, site_id: int = 1) -> Entry | None:
        stmt = (
            select(Entry)
            .options(selectinload(Entry.category), selectinload(Entry.tags), selectinload(Entry.series))
            .where(Entry.site_id == site_id, Entry.id == entry_id)
        )
        return (await self.db.execute(stmt)).scalar_one_or_none()

    async def get_redirect(self, old_slug: str, *, site_id: int = 1) -> SlugRedirect | None:
        return (
            await self.db.execute(
                select(SlugRedirect).where(
                    SlugRedirect.site_id == site_id,
                    SlugRedirect.old_slug == old_slug,
                    SlugRedirect.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()

    async def list_categories_with_counts(self, *, site_id: int = 1) -> list[tuple[Category, int]]:
        cats = list(
            (await self.db.execute(select(Category).where(Category.site_id == site_id).order_by(Category.sort_order.asc(), Category.id.asc())))
            .scalars()
            .all()
        )
        counts_rows = (
            await self.db.execute(
                select(Entry.category_id, func.count(Entry.id))
                .where(Entry.site_id == site_id, Entry.status == "published")
                .group_by(Entry.category_id)
            )
        ).all()
        counts = {cid: int(cnt) for cid, cnt in counts_rows if cid is not None}
        return [(c, counts.get(c.id, 0)) for c in cats]

    async def list_tags(self, *, site_id: int = 1) -> list[Tag]:
        return list((await self.db.execute(select(Tag).where(Tag.site_id == site_id).order_by(Tag.name.asc()))).scalars().all())

    async def list_series(self, *, site_id: int = 1) -> list[Series]:
        return list(
            (await self.db.execute(select(Series).where(Series.site_id == site_id).order_by(Series.sort_order.asc(), Series.id.asc())))
            .scalars()
            .all()
        )

    async def list_revisions(self, entry_id: int, limit: int = 10) -> list[EntryRevision]:
        return list(
            (
                await self.db.execute(
                    select(EntryRevision).where(EntryRevision.entry_id == entry_id).order_by(EntryRevision.id.desc()).limit(limit)
                )
            )
            .scalars()
            .all()
        )

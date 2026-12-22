"""ContentService: transactional business orchestration, pre-rendering, events, buffered views."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.cache import CacheBackend
from dawncms.core.events import EntryCreated, EntryDeleted, EntryPublished, EntryUpdated, EventBus
from dawncms.modules.content.models import Category, Entry, EntryRevision, Series, SlugRedirect, Tag
from dawncms.modules.content.renderer import estimate_read_time, render_markdown
from dawncms.modules.content.repository import ContentRepository
from dawncms.modules.content.schemas import EntryCreateIn, EntryUpdateIn


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def slugify(text: str, fallback_prefix: str = "entry") -> str:
    raw = (text or "").lower().strip()
    raw = re.sub(r"[^a-z0-9\s\-]+", " ", raw)
    raw = re.sub(r"[\s_]+", "-", raw)
    raw = re.sub(r"-+", "-", raw).strip("-")
    if not raw:
        raw = f"{fallback_prefix}-{_utcnow().strftime('%Y%m%d%H%M%S')}"
    return raw[:96]


class ContentService:
    def __init__(self, db: AsyncSession, cache: CacheBackend, events: EventBus) -> None:
        self.db = db
        self.cache = cache
        self.events = events
        self.repo = ContentRepository(db)

    async def ensure_default_taxonomy(self, site_id: int = 1) -> Category:
        cat = (
            await self.db.execute(select(Category).where(Category.site_id == site_id, Category.slug == "uncategorized"))
        ).scalar_one_or_none()
        if not cat:
            cat = Category(site_id=site_id, name="未分类", slug="uncategorized", description="默认分类", sort_order=99)
            self.db.add(cat)
            await self.db.commit()
            await self.db.refresh(cat)
        return cat

    async def _ensure_unique_slug(self, base: str, *, site_id: int = 1, exclude_id: int | None = None) -> str:
        candidate = slugify(base)
        counter = 1
        while True:
            stmt = select(Entry.id).where(Entry.site_id == site_id, Entry.slug == candidate)
            if exclude_id:
                stmt = stmt.where(Entry.id != exclude_id)
            if not (await self.db.execute(stmt)).first():
                return candidate
            candidate = f"{slugify(base)}-{counter}"
            counter += 1

    async def create_entry(
        self,
        data: EntryCreateIn,
        *,
        author_id: int | None = None,
        default_author: str = "站长",
        site_id: int = 1,
    ) -> Entry:
        slug = await self._ensure_unique_slug(data.slug or data.title, site_id=site_id)
        html, toc = render_markdown(data.content_md)
        read_time = data.read_time.strip() or estimate_read_time(data.content_md)

        cat_id = data.category_id
        if cat_id is None:
            default_cat = await self.ensure_default_taxonomy(site_id)
            cat_id = default_cat.id

        tags: list[Tag] = []
        if data.tag_ids:
            tags = list((await self.db.execute(select(Tag).where(Tag.site_id == site_id, Tag.id.in_(data.tag_ids)))).scalars().all())

        now = _utcnow()
        entry = Entry(
            site_id=site_id,
            content_type=data.content_type,
            slug=slug,
            title=data.title.strip(),
            description=data.description.strip(),
            content_md=data.content_md,
            content_html=html,
            toc_json=toc,
            custom_fields=data.custom_fields,
            category_id=cat_id,
            series_id=data.series_id,
            series_order=data.series_order,
            author_id=author_id,
            author_name=data.author_name.strip() or default_author,
            read_time=read_time,
            keywords=data.keywords.strip(),
            cover_image=data.cover_image.strip(),
            template=data.template,
            visibility=data.visibility,
            status=data.status,
            scheduled_at=data.scheduled_at,
            published_at=now if data.status == "published" else None,
            tags=tags,
        )
        self.db.add(entry)
        await self.db.commit()
        entry = await self.repo.get_by_id(entry.id, site_id=site_id)  # type: ignore[assignment]
        await self.cache.delete_prefix(f"site:{site_id}:content:")

        await self.events.publish(EntryCreated(site_id=site_id, entry_id=entry.id, slug=entry.slug, content_type=entry.content_type))
        if entry.status == "published":
            await self.events.publish(
                EntryPublished(site_id=site_id, entry_id=entry.id, slug=entry.slug, title=entry.title, content_type=entry.content_type)
            )
        return entry

    async def update_entry(
        self,
        entry_id: int,
        data: EntryUpdateIn,
        *,
        edited_by: str = "admin",
        site_id: int = 1,
    ) -> Entry | None:
        entry = await self.repo.get_by_id(entry_id, site_id=site_id)
        if not entry:
            return None

        # Single transaction: save revision + update entry + register 301 redirect + sync tags
        was_published = entry.status == "published"
        old_slug = entry.slug
        changed: list[str] = []

        self.db.add(
            EntryRevision(
                entry_id=entry.id,
                title=entry.title,
                description=entry.description,
                keywords=entry.keywords,
                content_md=entry.content_md,
                edited_by=edited_by,
            )
        )

        patch = data.model_dump(exclude_unset=True)
        if "slug" in patch and patch["slug"]:
            new_slug = await self._ensure_unique_slug(patch["slug"], site_id=site_id, exclude_id=entry.id)
            if new_slug != old_slug:
                entry.slug = new_slug
                changed.append("slug")
                await self._upsert_slug_redirect(entry.id, old_slug, new_slug, site_id=site_id)
            patch.pop("slug", None)

        if "tag_ids" in patch:
            tag_ids = patch.pop("tag_ids") or []
            entry.tags = list((await self.db.execute(select(Tag).where(Tag.site_id == site_id, Tag.id.in_(tag_ids)))).scalars().all()) if tag_ids else []
            changed.append("tags")

        if "content_md" in patch and patch["content_md"] is not None:
            entry.content_md = patch.pop("content_md")
            entry.content_html, entry.toc_json = render_markdown(entry.content_md)
            if "read_time" not in patch or not patch.get("read_time"):
                entry.read_time = estimate_read_time(entry.content_md)
            changed.append("content_md")

        for field_name, val in patch.items():
            if hasattr(entry, field_name):
                setattr(entry, field_name, val)
                changed.append(field_name)

        if entry.status == "published" and entry.published_at is None:
            entry.published_at = _utcnow()

        await self.db.commit()
        entry = await self.repo.get_by_id(entry.id, site_id=site_id)  # type: ignore[assignment]
        await self.cache.delete_prefix(f"site:{site_id}:content:")

        await self.events.publish(EntryUpdated(site_id=site_id, entry_id=entry.id, slug=entry.slug, changed_fields=changed))
        if not was_published and entry.status == "published":
            await self.events.publish(
                EntryPublished(site_id=site_id, entry_id=entry.id, slug=entry.slug, title=entry.title, content_type=entry.content_type)
            )
        return entry

    async def _upsert_slug_redirect(self, entry_id: int, old_slug: str, new_slug: str, *, site_id: int = 1) -> None:
        # Update existing redirect chains pointing to this entry
        await self.db.execute(
            update(SlugRedirect)
            .where(SlugRedirect.site_id == site_id, SlugRedirect.entry_id == entry_id)
            .values(new_slug=new_slug, is_active=True)
        )
        existing = (
            await self.db.execute(
                select(SlugRedirect).where(SlugRedirect.site_id == site_id, SlugRedirect.old_slug == old_slug)
            )
        ).scalar_one_or_none()
        if existing:
            existing.entry_id = entry_id
            existing.new_slug = new_slug
            existing.is_active = True
        else:
            self.db.add(SlugRedirect(site_id=site_id, entry_id=entry_id, old_slug=old_slug, new_slug=new_slug, is_active=True))

    async def delete_entry(self, entry_id: int, *, site_id: int = 1) -> bool:
        entry = await self.repo.get_by_id(entry_id, site_id=site_id)
        if not entry:
            return False
        slug = entry.slug
        await self.db.execute(delete(Entry).where(Entry.id == entry_id, Entry.site_id == site_id))
        await self.db.commit()
        await self.cache.delete_prefix(f"site:{site_id}:content:")
        await self.events.publish(EntryDeleted(site_id=site_id, entry_id=entry_id, slug=slug))
        return True

    async def flush_view_counts(self, deltas: dict[int, int]) -> None:
        """Batch-apply buffered view counts so GET requests never acquire SQLite write locks."""
        if not deltas:
            return
        for entry_id, inc in deltas.items():
            if inc > 0:
                await self.db.execute(
                    update(Entry).where(Entry.id == entry_id).values(view_count=Entry.view_count + inc)
                )
        await self.db.commit()

    # ---- Taxonomies ----

    async def create_category(self, name: str, slug: str = "", description: str = "", sort_order: int = 0, is_series: bool = False, site_id: int = 1) -> Category:
        cat = Category(
            site_id=site_id,
            name=name.strip(),
            slug=slugify(slug or name, fallback_prefix="cat"),
            description=description.strip(),
            sort_order=sort_order,
            is_series=is_series,
        )
        self.db.add(cat)
        await self.db.commit()
        await self.db.refresh(cat)
        return cat

    async def create_tag(self, name: str, slug: str = "", site_id: int = 1) -> Tag:
        tag = Tag(site_id=site_id, name=name.strip(), slug=slugify(slug or name, fallback_prefix="tag"))
        self.db.add(tag)
        await self.db.commit()
        await self.db.refresh(tag)
        return tag

    async def create_series(self, name: str, slug: str = "", description: str = "", sort_order: int = 0, site_id: int = 1) -> Series:
        series = Series(
            site_id=site_id,
            name=name.strip(),
            slug=slugify(slug or name, fallback_prefix="series"),
            description=description.strip(),
            sort_order=sort_order,
        )
        self.db.add(series)
        await self.db.commit()
        await self.db.refresh(series)
        return series

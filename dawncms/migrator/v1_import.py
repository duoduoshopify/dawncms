"""Idempotent DawnCMS v1 (blog.db) -> v2 SQLAlchemy schema migrator.

Opens the v1 SQLite database strictly in read-only URI mode so the legacy database is never modified.
"""

from __future__ import annotations

import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.config import Settings
from dawncms.core.database import Database
from dawncms.modules.content.models import (
    Category,
    Entry,
    EntryRevision,
    Series,
    SlugRedirect,
    Tag,
    entry_tags,
)
from dawncms.modules.content.renderer import estimate_read_time, render_markdown
from dawncms.modules.identity.models import Member, User
from dawncms.modules.media.models import MediaAsset, MediaUsage
from dawncms.modules.site.models import NavLink, NewsletterSubscriber, Site, SiteSetting


@dataclass
class MigrationReport:
    users: int = 0
    categories: int = 0
    series: int = 0
    tags: int = 0
    entries: int = 0
    entry_tags: int = 0
    revisions: int = 0
    redirects: int = 0
    media_assets: int = 0
    media_usages: int = 0
    members: int = 0
    nav_links: int = 0
    subscribers: int = 0
    site_settings: int = 0
    uploads_copied: int = 0
    skipped: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "users": self.users,
            "categories": self.categories,
            "series": self.series,
            "tags": self.tags,
            "entries": self.entries,
            "entry_tags": self.entry_tags,
            "revisions": self.revisions,
            "redirects": self.redirects,
            "media_assets": self.media_assets,
            "media_usages": self.media_usages,
            "members": self.members,
            "nav_links": self.nav_links,
            "subscribers": self.subscribers,
            "site_settings": self.site_settings,
            "uploads_copied": self.uploads_copied,
            "skipped": self.skipped,
        }


def _parse_dt(raw: Any) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:19], fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    return row is not None


def _fetch_rows(conn: sqlite3.Connection, table: str) -> list[sqlite3.Row]:
    if not _table_exists(conn, table):
        return []
    return list(conn.execute(f"SELECT * FROM {table}").fetchall())


def _col(row: sqlite3.Row, key: str, default: Any = "") -> Any:
    return row[key] if key in row.keys() and row[key] is not None else default


async def import_v1_database(
    v1_db_path: Path,
    db: Database,
    settings: Settings,
    *,
    uploads_src_dir: Path | None = None,
    dry_run: bool = False,
    site_id: int = 1,
) -> MigrationReport:
    """Import all content, taxonomy, users, media, navigation, and settings from v1 blog.db."""
    src_path = Path(v1_db_path).resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"v1 SQLite database not found: {src_path}")

    # Open strictly read-only so legacy blog.db is NEVER altered
    conn = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    report = MigrationReport()

    try:
        await db.create_all()
        async with db.session_factory() as sess:
            await _ensure_site(sess, settings, site_id)

            # 1. Admins -> Users (preserves v1 PBKDF2 password_hash for seamless Argon2id upgrade on login)
            user_id_by_name: dict[str, int] = {}
            for row in _fetch_rows(conn, "admins"):
                username = str(_col(row, "username")).strip()
                if not username:
                    continue
                existing = (await sess.execute(select(User).where(User.username == username))).scalar_one_or_none()
                if existing:
                    if existing.is_initial_password:
                        existing.password_hash = str(_col(row, "password_hash"))
                        existing.password_version = int(_col(row, "password_version", 1) or 1)
                        existing.email = str(_col(row, "email", ""))
                        existing.totp_secret = str(_col(row, "totp_secret", ""))
                        existing.totp_enabled = bool(_col(row, "totp_enabled", 0))
                        existing.is_initial_password = bool(_col(row, "is_initial", 0))
                        report.users += 1
                    user_id_by_name[username] = existing.id
                else:
                    u = User(
                        site_id=site_id,
                        username=username,
                        email=str(_col(row, "email", "")),
                        display_name=username,
                        password_hash=str(_col(row, "password_hash")),
                        password_version=int(_col(row, "password_version", 1) or 1),
                        role="owner",
                        is_active=True,
                        is_initial_password=bool(_col(row, "is_initial", 0)),
                        totp_secret=str(_col(row, "totp_secret", "")),
                        totp_enabled=bool(_col(row, "totp_enabled", 0)),
                        last_login_at=_parse_dt(_col(row, "last_login_at", "")),
                        created_at=_parse_dt(_col(row, "created_at")) or datetime.now(timezone.utc),
                    )
                    sess.add(u)
                    await sess.flush()
                    user_id_by_name[username] = u.id
                    report.users += 1

            # 2. Categories
            cat_by_name: dict[str, Category] = {}
            existing_cats = (await sess.execute(select(Category).where(Category.site_id == site_id))).scalars().all()
            for c in existing_cats:
                cat_by_name[c.name] = c

            for row in _fetch_rows(conn, "categories"):
                name = str(_col(row, "name")).strip()
                slug = str(_col(row, "slug")).strip()
                if not name or not slug:
                    continue
                if name in cat_by_name:
                    cat_by_name[name].is_series = bool(_col(row, "is_series", 0))
                    cat_by_name[name].sort_order = int(_col(row, "sort_order", 0) or 0)
                    continue
                existing_slug = (
                    await sess.execute(select(Category).where(Category.site_id == site_id, Category.slug == slug))
                ).scalar_one_or_none()
                if existing_slug:
                    cat_by_name[name] = existing_slug
                    continue
                cat = Category(
                    site_id=site_id,
                    name=name,
                    slug=slug,
                    description=str(_col(row, "description", "")),
                    sort_order=int(_col(row, "sort_order", 0) or 0),
                    is_series=bool(_col(row, "is_series", 0)),
                )
                sess.add(cat)
                await sess.flush()
                cat_by_name[name] = cat
                report.categories += 1

            # 3. Series
            series_id_map: dict[int, int] = {}
            for row in _fetch_rows(conn, "series"):
                old_id = int(_col(row, "id", 0))
                slug = str(_col(row, "slug")).strip()
                name = str(_col(row, "name")).strip()
                if not slug or not name:
                    continue
                existing = (
                    await sess.execute(select(Series).where(Series.site_id == site_id, Series.slug == slug))
                ).scalar_one_or_none()
                if existing:
                    series_id_map[old_id] = existing.id
                else:
                    s = Series(
                        site_id=site_id,
                        name=name,
                        slug=slug,
                        description=str(_col(row, "description", "")),
                        sort_order=int(_col(row, "sort_order", 0) or 0),
                    )
                    sess.add(s)
                    await sess.flush()
                    series_id_map[old_id] = s.id
                    report.series += 1

            # 4. Tags
            tag_id_map: dict[int, Tag] = {}
            for row in _fetch_rows(conn, "tags"):
                old_id = int(_col(row, "id", 0))
                slug = str(_col(row, "slug")).strip()
                name = str(_col(row, "name")).strip()
                if not slug or not name:
                    continue
                existing = (
                    await sess.execute(select(Tag).where(Tag.site_id == site_id, Tag.slug == slug))
                ).scalar_one_or_none()
                if existing:
                    tag_id_map[old_id] = existing
                else:
                    t = Tag(site_id=site_id, name=name, slug=slug)
                    sess.add(t)
                    await sess.flush()
                    tag_id_map[old_id] = t
                    report.tags += 1

            # 5. Posts -> Entries (pre-render Markdown + sanitize HTML + extract TOC!)
            entry_id_map: dict[int, Entry] = {}
            default_owner_id = next(iter(user_id_by_name.values()), None)
            for row in _fetch_rows(conn, "posts"):
                old_id = int(_col(row, "id", 0))
                slug = str(_col(row, "slug")).strip()
                title = str(_col(row, "title")).strip()
                if not slug or not title:
                    report.skipped.append(f"post#{old_id}: missing slug or title")
                    continue

                existing = (
                    await sess.execute(select(Entry).where(Entry.site_id == site_id, Entry.slug == slug))
                ).scalar_one_or_none()
                if existing:
                    entry_id_map[old_id] = existing
                    continue

                cat_name = str(_col(row, "category", "未分类")).strip() or "未分类"
                cat = cat_by_name.get(cat_name)
                if not cat:
                    # Auto-create missing category from post text
                    cslug = "uncategorized" if cat_name == "未分类" else f"cat-{len(cat_by_name) + 1}"
                    cat = Category(site_id=site_id, name=cat_name, slug=cslug)
                    sess.add(cat)
                    await sess.flush()
                    cat_by_name[cat_name] = cat
                    report.categories += 1

                content_md = str(_col(row, "content", ""))
                content_html, toc_json = render_markdown(content_md)
                is_published = bool(_col(row, "is_published", 0))
                sched_dt = _parse_dt(_col(row, "scheduled_at", ""))
                created_dt = _parse_dt(_col(row, "created_at")) or datetime.now(timezone.utc)
                updated_dt = _parse_dt(_col(row, "updated_at")) or created_dt

                if is_published:
                    status = "published"
                elif sched_dt:
                    status = "scheduled"
                else:
                    status = "draft"

                old_series_id = int(_col(row, "series_id", 0) or 0)
                entry = Entry(
                    site_id=site_id,
                    content_type="post",
                    slug=slug,
                    title=title,
                    description=str(_col(row, "description", "")),
                    content_md=content_md,
                    content_html=content_html,
                    toc_json=toc_json,
                    custom_fields={},
                    category_id=cat.id,
                    series_id=series_id_map.get(old_series_id) if old_series_id else None,
                    series_order=int(_col(row, "series_order", 0) or 0),
                    author_id=default_owner_id,
                    author_name=str(_col(row, "author", settings.default_author)),
                    read_time=str(_col(row, "read_time", "")) or estimate_read_time(content_md),
                    keywords=str(_col(row, "keywords", "")),
                    cover_image=str(_col(row, "cover_image", "")),
                    template=str(_col(row, "template", "default")) or "default",
                    visibility=str(_col(row, "visibility", "public")) or "public",
                    status=status,
                    scheduled_at=sched_dt,
                    published_at=created_dt if status == "published" else None,
                    view_count=int(_col(row, "view_count", 0) or 0),
                    created_at=created_dt,
                    updated_at=updated_dt,
                )
                sess.add(entry)
                await sess.flush()
                entry_id_map[old_id] = entry
                report.entries += 1

            # 6. Post-Tag relations (direct association table insert — avoids async lazy-load)
            existing_pairs = {
                (int(r[0]), int(r[1]))
                for r in (await sess.execute(select(entry_tags.c.entry_id, entry_tags.c.tag_id))).all()
            }
            for row in _fetch_rows(conn, "post_tags"):
                old_pid = int(_col(row, "post_id", 0))
                old_tid = int(_col(row, "tag_id", 0))
                entry = entry_id_map.get(old_pid)
                tag = tag_id_map.get(old_tid)
                if entry and tag and (entry.id, tag.id) not in existing_pairs:
                    await sess.execute(entry_tags.insert().values(entry_id=entry.id, tag_id=tag.id))
                    existing_pairs.add((entry.id, tag.id))
                    report.entry_tags += 1

            # 7. Revisions
            for row in _fetch_rows(conn, "blog_post_revisions"):
                old_pid = int(_col(row, "post_id", 0))
                entry = entry_id_map.get(old_pid)
                if not entry:
                    continue
                sess.add(
                    EntryRevision(
                        entry_id=entry.id,
                        title=str(_col(row, "title", "")),
                        description=str(_col(row, "description", "")),
                        keywords=str(_col(row, "keywords", "")),
                        content_md=str(_col(row, "content", "")),
                        edited_by=str(_col(row, "edited_by", "")),
                        created_at=_parse_dt(_col(row, "created_at")) or datetime.now(timezone.utc),
                    )
                )
                report.revisions += 1

            # 8. Slug redirects
            for row in _fetch_rows(conn, "post_slug_redirects"):
                old_pid = int(_col(row, "post_id", 0))
                old_slug = str(_col(row, "old_slug")).strip()
                new_slug = str(_col(row, "new_slug")).strip()
                entry = entry_id_map.get(old_pid)
                if not entry or not old_slug or not new_slug:
                    continue
                exists = (
                    await sess.execute(
                        select(SlugRedirect).where(SlugRedirect.site_id == site_id, SlugRedirect.old_slug == old_slug)
                    )
                ).scalar_one_or_none()
                if not exists:
                    sess.add(
                        SlugRedirect(
                            site_id=site_id,
                            entry_id=entry.id,
                            old_slug=old_slug,
                            new_slug=new_slug,
                            is_active=bool(_col(row, "is_active", 1)),
                            created_at=_parse_dt(_col(row, "created_at")) or datetime.now(timezone.utc),
                        )
                    )
                    report.redirects += 1

            # 9. Media assets & usages
            media_id_map: dict[int, int] = {}
            for row in _fetch_rows(conn, "media_assets"):
                old_mid = int(_col(row, "id", 0))
                file_url = str(_col(row, "file_url", ""))
                if not file_url:
                    continue
                existing = (
                    await sess.execute(
                        select(MediaAsset).where(MediaAsset.site_id == site_id, MediaAsset.file_url == file_url)
                    )
                ).scalar_one_or_none()
                if existing:
                    media_id_map[old_mid] = existing.id
                    continue
                asset = MediaAsset(
                    site_id=site_id,
                    storage_key=str(_col(row, "file_name", "")) or Path(file_url).name,
                    thumb_key=Path(str(_col(row, "thumb_url", ""))).name if _col(row, "thumb_url", "") else "",
                    file_url=file_url,
                    thumb_url=str(_col(row, "thumb_url", "")),
                    original_name=str(_col(row, "original_name", "")) or Path(file_url).name,
                    mime_type=str(_col(row, "mime_type", "")),
                    size_bytes=int(_col(row, "size_bytes", 0) or 0),
                    width=int(_col(row, "width", 0) or 0),
                    height=int(_col(row, "height", 0) or 0),
                    alt_text=str(_col(row, "alt_text", "")),
                    created_by=str(_col(row, "created_by", "")),
                    created_at=_parse_dt(_col(row, "created_at")) or datetime.now(timezone.utc),
                )
                sess.add(asset)
                await sess.flush()
                media_id_map[old_mid] = asset.id
                report.media_assets += 1

            for row in _fetch_rows(conn, "media_usages"):
                mid = media_id_map.get(int(_col(row, "media_id", 0)))
                entry = entry_id_map.get(int(_col(row, "post_id", 0)))
                usage_type = str(_col(row, "usage_type", "content_image"))
                if not mid or not entry:
                    continue
                exists = (
                    await sess.execute(
                        select(MediaUsage).where(
                            MediaUsage.media_id == mid,
                            MediaUsage.entry_id == entry.id,
                            MediaUsage.usage_type == usage_type,
                        )
                    )
                ).scalar_one_or_none()
                if not exists:
                    sess.add(MediaUsage(media_id=mid, entry_id=entry.id, usage_type=usage_type))
                    report.media_usages += 1

            # 10. Members
            for row in _fetch_rows(conn, "members"):
                email = str(_col(row, "email")).strip().lower()
                if not email:
                    continue
                exists = (
                    await sess.execute(select(Member).where(Member.site_id == site_id, Member.email == email))
                ).scalar_one_or_none()
                if not exists:
                    sess.add(
                        Member(
                            site_id=site_id,
                            email=email,
                            name=str(_col(row, "name", "")),
                            password_hash=str(_col(row, "password_hash", "")),
                            is_active=bool(_col(row, "is_active", 1)),
                            email_verified=bool(_col(row, "email_verified", 0)),
                            last_login_at=_parse_dt(_col(row, "last_login_at", "")),
                            created_at=_parse_dt(_col(row, "created_at")) or datetime.now(timezone.utc),
                        )
                    )
                    report.members += 1

            # 11. Nav links (if v1 has nav links, replace default seed links)
            v1_navs = _fetch_rows(conn, "nav_links")
            if v1_navs:
                await sess.execute(delete(NavLink).where(NavLink.site_id == site_id))
                for row in v1_navs:
                    sess.add(
                        NavLink(
                            site_id=site_id,
                            location=str(_col(row, "location", "header")),
                            label=str(_col(row, "label", "")),
                            url=str(_col(row, "url", "/")),
                            sort_order=int(_col(row, "sort_order", 0) or 0),
                            is_active=bool(_col(row, "is_active", 1)),
                            created_at=_parse_dt(_col(row, "created_at")) or datetime.now(timezone.utc),
                        )
                    )
                    report.nav_links += 1

            # 12. Newsletter subscribers
            for row in _fetch_rows(conn, "newsletter_subscribers"):
                email = str(_col(row, "email")).strip().lower()
                token = str(_col(row, "token")).strip()
                if not email or not token:
                    continue
                exists = (
                    await sess.execute(
                        select(NewsletterSubscriber).where(
                            NewsletterSubscriber.site_id == site_id,
                            NewsletterSubscriber.email == email,
                        )
                    )
                ).scalar_one_or_none()
                if not exists:
                    sess.add(
                        NewsletterSubscriber(
                            site_id=site_id,
                            email=email,
                            token=token,
                            is_active=bool(_col(row, "is_active", 1)),
                            created_at=_parse_dt(_col(row, "created_at")) or datetime.now(timezone.utc),
                        )
                    )
                    report.subscribers += 1

            # 13. Site settings (includes theme settings, home_sections, custom CSS, site_name, etc.)
            existing_settings = {
                r.key: r
                for r in (await sess.execute(select(SiteSetting).where(SiteSetting.site_id == site_id))).scalars().all()
            }
            for row in _fetch_rows(conn, "site_settings"):
                k = str(_col(row, "key")).strip()
                v = str(_col(row, "value", ""))
                if not k:
                    continue
                if k in existing_settings:
                    existing_settings[k].value = v
                else:
                    sess.add(SiteSetting(site_id=site_id, key=k, value=v))
                report.site_settings += 1

            if dry_run:
                await sess.rollback()
            else:
                await sess.commit()

        # 14. Optionally copy uploads directory
        if uploads_src_dir and uploads_src_dir.is_dir() and not dry_run:
            settings.upload_dir.mkdir(parents=True, exist_ok=True)
            for item in uploads_src_dir.rglob("*"):
                if item.is_file():
                    rel = item.relative_to(uploads_src_dir)
                    dest = settings.upload_dir / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    if not dest.exists():
                        shutil.copy2(item, dest)
                        report.uploads_copied += 1

        return report
    finally:
        conn.close()


async def _ensure_site(sess: AsyncSession, settings: Settings, site_id: int) -> None:
    site = await sess.get(Site, site_id)
    if not site:
        sess.add(
            Site(
                id=site_id,
                slug="default",
                name=settings.site_name,
                tagline=settings.site_tagline,
                domain=settings.site_host,
                is_active=True,
            )
        )
        await sess.flush()
        if sess.bind and sess.bind.dialect.name == "postgresql":
            await sess.execute(
                text("SELECT setval(pg_get_serial_sequence('sites', 'id'), COALESCE((SELECT MAX(id) FROM sites), 1))")
            )

"""Content domain SQLAlchemy models (normalized FK relations, composite indexes, custom_fields)."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from dawncms.core.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


entry_tags = Table(
    "entry_tags",
    Base.metadata,
    Column("entry_id", ForeignKey("entries.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
)


class Category(Base):
    __tablename__ = "categories"
    __table_args__ = (
        UniqueConstraint("site_id", "slug", name="uq_categories_site_slug"),
        UniqueConstraint("site_id", "name", name="uq_categories_site_name"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), default=1, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    is_series: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class Series(Base):
    __tablename__ = "series"
    __table_args__ = (UniqueConstraint("site_id", "slug", name="uq_series_site_slug"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), default=1, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class Tag(Base):
    __tablename__ = "tags"
    __table_args__ = (UniqueConstraint("site_id", "slug", name="uq_tags_site_slug"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), default=1, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), nullable=False)


class Entry(Base):
    """Extensible CMS content entry (post / page / doc / custom content types)."""

    __tablename__ = "entries"
    __table_args__ = (
        UniqueConstraint("site_id", "slug", name="uq_entries_site_slug"),
        Index("ix_entries_list_live", "site_id", "content_type", "status", "visibility", "published_at"),
        Index("ix_entries_category", "site_id", "category_id", "status"),
        Index("ix_entries_series", "site_id", "series_id", "series_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), default=1, nullable=False)
    content_type: Mapped[str] = mapped_column(String(32), default="post", nullable=False)  # post | page | doc | ...
    slug: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    content_md: Mapped[str] = mapped_column(Text, default="", nullable=False)
    content_html: Mapped[str] = mapped_column(Text, default="", nullable=False)  # Pre-rendered & sanitized on write
    toc_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    custom_fields: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"), nullable=True)
    series_id: Mapped[int | None] = mapped_column(ForeignKey("series.id", ondelete="SET NULL"), nullable=True)
    series_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    author_name: Mapped[str] = mapped_column(String(80), default="站长", nullable=False)

    read_time: Mapped[str] = mapped_column(String(32), default="5分钟", nullable=False)
    keywords: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    cover_image: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    template: Mapped[str] = mapped_column(String(64), default="default", nullable=False)
    visibility: Mapped[str] = mapped_column(String(32), default="public", nullable=False)  # public | member | admin_only
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)  # draft | published | scheduled
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    view_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False)

    category: Mapped[Category | None] = relationship(lazy="joined")
    series: Mapped[Series | None] = relationship(lazy="selectin")
    tags: Mapped[list[Tag]] = relationship(secondary=entry_tags, lazy="selectin")


class EntryRevision(Base):
    __tablename__ = "entry_revisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("entries.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    keywords: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    content_md: Mapped[str] = mapped_column(Text, default="", nullable=False)
    edited_by: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)


class SlugRedirect(Base):
    __tablename__ = "slug_redirects"
    __table_args__ = (UniqueConstraint("site_id", "old_slug", name="uq_slug_redirects_site_old"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sites.id", ondelete="CASCADE"), default=1, nullable=False)
    entry_id: Mapped[int] = mapped_column(ForeignKey("entries.id", ondelete="CASCADE"), nullable=False, index=True)
    old_slug: Mapped[str] = mapped_column(String(128), nullable=False)
    new_slug: Mapped[str] = mapped_column(String(128), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

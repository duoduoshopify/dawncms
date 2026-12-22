"""Pydantic schemas for Content APIs (Headless + Admin)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    slug: str = Field(default="", max_length=80)
    description: str = ""
    sort_order: int = 0
    is_series: bool = False


class CategoryOut(BaseModel):
    id: int
    name: str
    slug: str
    description: str
    sort_order: int
    is_series: bool
    post_count: int = 0

    model_config = {"from_attributes": True}


class TagIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    slug: str = Field(default="", max_length=80)


class TagOut(BaseModel):
    id: int
    name: str
    slug: str

    model_config = {"from_attributes": True}


class SeriesIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    slug: str = Field(default="", max_length=120)
    description: str = ""
    sort_order: int = 0


class SeriesOut(BaseModel):
    id: int
    name: str
    slug: str
    description: str
    sort_order: int

    model_config = {"from_attributes": True}


class EntryCreateIn(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    slug: str = ""
    content_type: str = Field(default="post", pattern="^[a-z][a-z0-9_-]{1,30}$")
    description: str = ""
    content_md: str = ""
    category_id: int | None = None
    series_id: int | None = None
    series_order: int = 0
    author_name: str = ""
    read_time: str = ""
    keywords: str = ""
    cover_image: str = ""
    template: str = "default"
    visibility: str = Field(default="public", pattern="^(public|member|admin_only)$")
    status: str = Field(default="draft", pattern="^(draft|published|scheduled)$")
    scheduled_at: datetime | None = None
    tag_ids: list[int] = Field(default_factory=list)
    custom_fields: dict[str, Any] = Field(default_factory=dict)


class EntryUpdateIn(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    slug: str | None = None
    content_type: str | None = None
    description: str | None = None
    content_md: str | None = None
    category_id: int | None = None
    series_id: int | None = None
    series_order: int | None = None
    author_name: str | None = None
    read_time: str | None = None
    keywords: str | None = None
    cover_image: str | None = None
    template: str | None = None
    visibility: str | None = Field(default=None, pattern="^(public|member|admin_only)$")
    status: str | None = Field(default=None, pattern="^(draft|published|scheduled)$")
    scheduled_at: datetime | None = None
    tag_ids: list[int] | None = None
    custom_fields: dict[str, Any] | None = None


class EntrySummaryOut(BaseModel):
    """Lightweight summary DTO for list pages (never transfers full Markdown/HTML bodies)."""

    id: int
    content_type: str
    slug: str
    title: str
    description: str
    category: CategoryOut | None = None
    author_name: str
    read_time: str
    cover_image: str
    template: str
    visibility: str
    status: str
    view_count: int
    tags: list[TagOut] = Field(default_factory=list)
    published_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class EntryDetailOut(EntrySummaryOut):
    content_md: str = ""
    content_html: str = ""
    toc: list[dict[str, Any]] = Field(default_factory=list)
    keywords: str = ""
    series_id: int | None = None
    series_order: int = 0
    custom_fields: dict[str, Any] = Field(default_factory=dict)
    gated: bool = False


class PaginatedEntriesOut(BaseModel):
    items: list[EntrySummaryOut]
    total: int
    page: int
    per_page: int
    pages: int

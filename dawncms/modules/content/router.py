"""Headless Public & Admin REST API for Content & Taxonomies."""

from __future__ import annotations

import math

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.deps import AppContainer, get_container, get_db
from dawncms.modules.content.models import Entry
from dawncms.modules.content.schemas import (
    CategoryIn,
    CategoryOut,
    EntryCreateIn,
    EntryDetailOut,
    EntrySummaryOut,
    EntryUpdateIn,
    PaginatedEntriesOut,
    SeriesIn,
    SeriesOut,
    TagIn,
    TagOut,
)
from dawncms.modules.content.service import ContentService
from dawncms.modules.identity.rbac import AuthPrincipal, get_optional_principal, require_perm

router = APIRouter(tags=["content"])


def _to_summary(e: Entry) -> EntrySummaryOut:
    cat = CategoryOut.model_validate(e.category) if e.category else None
    return EntrySummaryOut(
        id=e.id,
        content_type=e.content_type,
        slug=e.slug,
        title=e.title,
        description=e.description,
        category=cat,
        author_name=e.author_name,
        read_time=e.read_time,
        cover_image=e.cover_image,
        template=e.template,
        visibility=e.visibility,
        status=e.status,
        view_count=e.view_count,
        tags=[TagOut.model_validate(t) for t in (e.tags or [])],
        published_at=e.published_at,
        created_at=e.created_at,
        updated_at=e.updated_at,
    )


def _to_detail(e: Entry, *, gated: bool = False, include_md: bool = False) -> EntryDetailOut:
    base = _to_summary(e).model_dump()
    return EntryDetailOut(
        **base,
        content_md=e.content_md if include_md and not gated else "",
        content_html="" if gated else e.content_html,
        toc=[] if gated else (e.toc_json or []),
        keywords=e.keywords,
        series_id=e.series_id,
        series_order=e.series_order,
        custom_fields=e.custom_fields or {},
        gated=gated,
    )


# ---- Public Headless API ----

@router.get("/api/v1/public/entries", response_model=PaginatedEntriesOut)
async def public_list_entries(
    page: int = Query(1, ge=1),
    per_page: int = Query(12, ge=1, le=50),
    content_type: str | None = "post",
    category: str | None = None,
    tag: str | None = None,
    series: str | None = None,
    q: str | None = None,
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    items, total = await svc.repo.list_entries_paginated(
        page=page,
        per_page=per_page,
        content_type=content_type,
        category_slug=category,
        tag_slug=tag,
        series_slug=series,
        search_q=q,
        live_only=True,
    )
    return PaginatedEntriesOut(
        items=[_to_summary(e) for e in items],
        total=total,
        page=page,
        per_page=per_page,
        pages=max(1, math.ceil(total / per_page)),
    )


@router.get("/api/v1/public/entries/{slug}", response_model=EntryDetailOut)
async def public_get_entry(
    slug: str,
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    entry = await svc.repo.get_by_slug(slug)
    is_admin = principal is not None
    if not entry or (entry.status != "published" and not is_admin):
        raise HTTPException(status_code=404, detail="Entry not found")
    if entry.visibility == "admin_only" and not is_admin:
        raise HTTPException(status_code=404, detail="Entry not found")
    gated = entry.visibility == "member" and not is_admin
    if not gated:
        container.view_buffer[entry.id] = container.view_buffer.get(entry.id, 0) + 1
    return _to_detail(entry, gated=gated)


@router.get("/api/v1/public/categories", response_model=list[CategoryOut])
async def public_list_categories(
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    pairs = await svc.repo.list_categories_with_counts()
    return [CategoryOut(**CategoryOut.model_validate(c).model_dump(exclude={"post_count"}), post_count=cnt) for c, cnt in pairs]


@router.get("/api/v1/public/tags", response_model=list[TagOut])
async def public_list_tags(
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    return [TagOut.model_validate(t) for t in await svc.repo.list_tags()]


# ---- Admin REST API ----

@router.get("/api/v1/admin/entries", response_model=PaginatedEntriesOut)
async def admin_list_entries(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    status: str | None = None,
    category: str | None = None,
    q: str | None = None,
    content_type: str | None = None,
    _principal: AuthPrincipal = Depends(require_perm("entry:read")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    items, total = await svc.repo.list_entries_paginated(
        page=page,
        per_page=per_page,
        content_type=content_type,
        category_slug=category,
        search_q=q,
        status=status,
        live_only=False,
    )
    return PaginatedEntriesOut(
        items=[_to_summary(e) for e in items],
        total=total,
        page=page,
        per_page=per_page,
        pages=max(1, math.ceil(total / per_page)),
    )


@router.get("/api/v1/admin/entries/{entry_id}", response_model=EntryDetailOut)
async def admin_get_entry(
    entry_id: int,
    _principal: AuthPrincipal = Depends(require_perm("entry:read")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    entry = await svc.repo.get_by_id(entry_id)
    if not entry:
        raise HTTPException(status_code=404, detail="Entry not found")
    return _to_detail(entry, include_md=True)


@router.post("/api/v1/admin/entries", response_model=EntryDetailOut, status_code=201)
async def admin_create_entry(
    body: EntryCreateIn,
    principal: AuthPrincipal = Depends(require_perm("entry:write")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if body.status == "published" and not principal.can("entry:publish"):
        raise HTTPException(status_code=403, detail="Missing permission: entry:publish")
    svc = ContentService(db, container.cache, container.events)
    entry = await svc.create_entry(
        body,
        author_id=principal.user.id,
        default_author=principal.user.display_name or container.settings.default_author,
    )
    return _to_detail(entry, include_md=True)


@router.patch("/api/v1/admin/entries/{entry_id}", response_model=EntryDetailOut)
async def admin_update_entry(
    entry_id: int,
    body: EntryUpdateIn,
    principal: AuthPrincipal = Depends(require_perm("entry:write")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if body.status == "published" and not principal.can("entry:publish"):
        raise HTTPException(status_code=403, detail="Missing permission: entry:publish")
    svc = ContentService(db, container.cache, container.events)
    entry = await svc.update_entry(entry_id, body, edited_by=principal.user.username)
    if not entry:
        raise HTTPException(status_code=404, detail="Entry not found")
    return _to_detail(entry, include_md=True)


@router.delete("/api/v1/admin/entries/{entry_id}")
async def admin_delete_entry(
    entry_id: int,
    _principal: AuthPrincipal = Depends(require_perm("entry:delete")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    ok = await svc.delete_entry(entry_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Entry not found")
    return {"ok": True}


@router.post("/api/v1/admin/categories", response_model=CategoryOut, status_code=201)
async def admin_create_category(
    body: CategoryIn,
    _principal: AuthPrincipal = Depends(require_perm("taxonomy:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    return CategoryOut.model_validate(
        await svc.create_category(body.name, body.slug, body.description, body.sort_order, body.is_series)
    )


@router.post("/api/v1/admin/tags", response_model=TagOut, status_code=201)
async def admin_create_tag(
    body: TagIn,
    _principal: AuthPrincipal = Depends(require_perm("taxonomy:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    return TagOut.model_validate(await svc.create_tag(body.name, body.slug))


@router.post("/api/v1/admin/series", response_model=SeriesOut, status_code=201)
async def admin_create_series(
    body: SeriesIn,
    _principal: AuthPrincipal = Depends(require_perm("taxonomy:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    return SeriesOut.model_validate(
        await svc.create_series(body.name, body.slug, body.description, body.sort_order)
    )

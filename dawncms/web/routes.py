"""Front-end SSR routes: home, category, tag, entry detail, search, sitemap, robots, RSS."""

from __future__ import annotations

import json
import math
from urllib.parse import quote
from xml.sax.saxutils import escape as xml_escape

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.deps import AppContainer, get_container, get_db
from dawncms.modules.content.models import Entry
from dawncms.modules.content.service import ContentService
from dawncms.modules.identity.rbac import AuthPrincipal, get_optional_principal
from dawncms.modules.site.service import SiteService
from dawncms.modules.theme.renderer import render_theme_template

router = APIRouter(include_in_schema=False)


def _entry_url(e: Entry) -> str:
    cat_slug = e.category.slug if e.category else "uncategorized"
    return f"/{cat_slug}/{e.slug}"


def _entry_card(e: Entry) -> dict:
    desc = e.description or ""
    return {
        "url": _entry_url(e),
        "title": e.title,
        "desc": desc[:110] + ("…" if len(desc) > 110 else ""),
        "cover": e.cover_image or "",
        "category": e.category.name if e.category else "未分类",
        "date": e.created_at.strftime("%Y-%m-%d") if e.created_at else "",
        "read_time": e.read_time,
        "views": e.view_count,
        "member": e.visibility == "member",
        "tags": [{"name": t.name, "slug": t.slug} for t in (e.tags or []) if not t.slug.startswith("hash-")],
    }


async def _render_site_page(
    request: Request,
    template: str,
    db: AsyncSession,
    container: AppContainer,
    principal: AuthPrincipal | None,
    *,
    title: str = "",
    desc: str = "",
    canonical: str = "",
    extra_ctx: dict | None = None,
) -> HTMLResponse:
    assert container.themes is not None
    site_svc = SiteService(db, container.cache, container.settings)
    cfg = await site_svc.get_all_settings()
    site_name = cfg.get("site_name") or container.settings.site_name
    site_tagline = cfg.get("site_tagline") or container.settings.site_tagline
    base_url = container.settings.site_base_url

    # Optional HMAC-signed theme preview
    q_preview = request.query_params.get("__theme_preview", "")
    q_sig = request.query_params.get("__sig", "")
    is_preview = container.themes.verify_preview_signature(q_preview, q_sig)
    active_theme = q_preview if is_preview else (cfg.get("active_theme") or "shimo")

    header_nav = await site_svc.get_nav_links("header")
    footer_nav = await site_svc.get_nav_links("footer")

    head_extras = container.hooks.collect_sync("head_extra", site_settings=cfg, request_path=request.url.path)
    extra_head = "\n".join(str(x) for x in head_extras if x)

    site_schema = '<script type="application/ld+json">' + json.dumps(
        {"@context": "https://schema.org", "@type": "WebSite", "name": site_name, "url": base_url},
        ensure_ascii=False,
    ) + "</script>"

    ctx = {
        "site_name": site_name,
        "site_tagline": site_tagline,
        "site_base_url": base_url,
        "site_schema": site_schema,
        "og_image": f"{base_url}/static/logo.svg",
        "page_title": f"{title} - {site_name}" if title else site_name,
        "page_desc": desc or site_tagline,
        "canonical": canonical or base_url,
        "nav": header_nav,
        "footer_nav": footer_nav,
        "is_admin": principal is not None,
        "member_name": request.session.get("member_name", ""),
        "extra_head": extra_head,
        "lang_switch": [],
    }
    if extra_ctx:
        ctx.update(extra_ctx)
        if extra_ctx.get("extra_head") and extra_head:
            ctx["extra_head"] = extra_head + "\n" + str(extra_ctx["extra_head"])

    html = render_theme_template(
        container.themes,
        template,
        theme_key=active_theme,
        site_settings=cfg,
        hooks=container.hooks,
        lang=request.cookies.get("site_lang", ""),
        preview=is_preview,
        context=ctx,
    )
    return HTMLResponse(html)


async def _build_sidebar_groups(
    svc: ContentService,
    cats: list[dict],
    *,
    include_admin: bool = False,
    current_slug: str = "",
) -> tuple[list[dict], list[dict]]:
    """Build lightweight sidebar groups (cat_groups & docs_groups) for directory/docs themes."""
    recent_all, _ = await svc.repo.list_entries_paginated(
        page=1, per_page=60, live_only=True, include_admin=include_admin
    )
    by_cat: dict[str, list[Entry]] = {}
    for e in recent_all:
        cslug = e.category.slug if e.category else "uncategorized"
        by_cat.setdefault(cslug, []).append(e)

    cat_groups: list[dict] = []
    docs_groups: list[dict] = []
    for c in cats:
        group_entries = by_cat.get(c["slug"], [])[:6]
        if not group_entries:
            continue
        cat_posts = [_entry_card(e) for e in group_entries]
        cat_groups.append({
            "name": c["name"],
            "slug": c["slug"],
            "url": c["url"],
            "is_series": c.get("is_series", False),
            "posts": cat_posts,
        })
        docs_groups.append({
            "name": c["name"],
            "slug": c["slug"],
            "url": c["url"],
            "is_series": c.get("is_series", False),
            "posts": [
                {
                    "title": e.title,
                    "url": _entry_url(e),
                    "current": bool(current_slug) and e.slug == current_slug,
                }
                for e in group_entries
            ],
        })
    return cat_groups, docs_groups


@router.get("/sitemap.xml")
async def sitemap_xml(
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    cache_key = "site:1:feeds:sitemap"
    cached = await container.cache.get(cache_key)
    if cached:
        return Response(cached, media_type="application/xml")

    svc = ContentService(db, container.cache, container.events)
    base = container.settings.site_base_url
    entries, _ = await svc.repo.list_entries_paginated(page=1, per_page=100, live_only=True)
    urls = [f"<url><loc>{base}/</loc><changefreq>weekly</changefreq><priority>1.0</priority></url>"]
    for e in entries:
        if e.visibility != "public":
            continue
        lastmod = e.updated_at.strftime("%Y-%m-%d") if e.updated_at else ""
        urls.append(f"<url><loc>{base}{_entry_url(e)}</loc><lastmod>{lastmod}</lastmod><priority>0.7</priority></url>")
    xml = '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + "\n".join(urls) + "\n</urlset>"
    await container.cache.set(cache_key, xml, ttl=300)
    return Response(xml, media_type="application/xml")


@router.get("/robots.txt")
async def robots_txt(container: AppContainer = Depends(get_container)):
    base = container.settings.site_base_url
    return Response(f"User-agent: *\nAllow: /\nDisallow: /dadmin\nDisallow: /api/v1/admin\nSitemap: {base}/sitemap.xml\n", media_type="text/plain")


@router.get("/feed.xml")
@router.get("/rss.xml")
async def rss_feed(
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    site_svc = SiteService(db, container.cache, container.settings)
    cfg = await site_svc.get_all_settings()
    site_name = cfg.get("site_name") or container.settings.site_name
    site_tagline = cfg.get("site_tagline") or container.settings.site_tagline
    base = container.settings.site_base_url
    entries, _ = await svc.repo.list_entries_paginated(page=1, per_page=30, live_only=True)
    items = []
    for e in entries:
        if e.visibility != "public":
            continue
        link = f"{base}{_entry_url(e)}"
        items.append(
            f"<item><title>{xml_escape(e.title)}</title><link>{link}</link>"
            f'<guid isPermaLink="true">{link}</guid>'
            f"<description>{xml_escape(e.description)}</description></item>"
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>'
        f"<title>{xml_escape(site_name)}</title><link>{base}</link><description>{xml_escape(site_tagline)}</description>"
        + "".join(items)
        + "</channel></rss>"
    )
    return Response(xml, media_type="application/rss+xml")


@router.get("/search")
async def search_page(
    request: Request,
    q: str = "",
    page: int = Query(1, ge=1),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    return await _render_list(request, db, container, principal, page=page, search_q=q.strip())


@router.get("/about")
async def about_page(
    request: Request,
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    html = (
        '<div class="text-center mb-6"><span class="eyebrow block mb-4">About</span>'
        '<h1 class="ff-serif text-4xl font-black text-[var(--ink)] mb-3">关于本站</h1>'
        '<p class="text-[var(--muted)]">Powered by DawnCMS v2 — Open-Core Hybrid Python CMS</p></div>'
    )
    return await _render_site_page(request, "page.html", db, container, principal, title="关于", extra_ctx={"content": html})


@router.get("/tag/{tag_slug}")
async def tag_page(
    request: Request,
    tag_slug: str,
    page: int = Query(1, ge=1),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    return await _render_list(request, db, container, principal, page=page, tag_slug=tag_slug)


@router.get("/")
async def home_page(
    request: Request,
    page: int = Query(1, ge=1),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    return await _render_list(request, db, container, principal, page=page, is_home=True)


async def _render_list(
    request: Request,
    db: AsyncSession,
    container: AppContainer,
    principal: AuthPrincipal | None,
    *,
    page: int = 1,
    category_slug: str = "",
    tag_slug: str = "",
    search_q: str = "",
    is_home: bool = False,
) -> HTMLResponse:
    per_page = 12
    svc = ContentService(db, container.cache, container.events)
    cat_pairs = await svc.repo.list_categories_with_counts()
    cats = [{"slug": c.slug, "name": c.name, "count": cnt, "url": f"/{c.slug}", "is_series": c.is_series} for c, cnt in cat_pairs]

    if category_slug and not any(c["slug"] == category_slug for c in cats):
        raise HTTPException(status_code=404, detail="Category not found")

    entries, total = await svc.repo.list_entries_paginated(
        page=page,
        per_page=per_page,
        category_slug=category_slug or None,
        tag_slug=tag_slug or None,
        search_q=search_q or None,
        live_only=True,
        include_admin=principal is not None,
    )
    pages = max(1, math.ceil(total / per_page))
    cards = [_entry_card(e) for e in entries]
    cat_groups, docs_groups = await _build_sidebar_groups(svc, cats, include_admin=principal is not None)
    base_url = f"/search?q={quote(search_q)}&page=" if search_q else (f"/{category_slug}?page=" if category_slug else "/?page=")

    if not cards:
        return await _render_site_page(
            request,
            "list.html",
            db,
            container,
            principal,
            title=f"搜索：{search_q}" if search_q else "首页",
            extra_ctx={
                "empty": True,
                "empty_msg": "暂无文章，登录 /dadmin 创建第一篇内容吧。",
                "cats": cats,
                "cat_groups": cat_groups,
                "docs_groups": docs_groups,
                "series_groups": [],
                "current_cat": category_slug,
                "q": search_q,
                "is_home": is_home,
            },
        )

    return await _render_site_page(
        request,
        "list.html",
        db,
        container,
        principal,
        title=f"搜索：{search_q}" if search_q else (category_slug or ""),
        extra_ctx={
            "heading": f"「{search_q}」的搜索结果" if search_q else (category_slug or container.settings.site_tagline),
            "sub_line": f"共 {total} 篇文章",
            "cats": cats,
            "current_cat": category_slug,
            "cat_groups": cat_groups,
            "series_groups": [],
            "docs_groups": docs_groups,
            "featured": cards[0],
            "recent": cards[1:5],
            "posts": cards,
            "page": page,
            "pages": pages,
            "total": total,
            "per_page": per_page,
            "base_url": base_url,
            "q": search_q,
            "is_home": is_home,
            "robots_meta": "noindex,follow" if search_q else "",
        },
    )


@router.get("/{cat_slug}")
async def category_page(
    request: Request,
    cat_slug: str,
    page: int = Query(1, ge=1),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    return await _render_list(request, db, container, principal, page=page, category_slug=cat_slug)


@router.get("/{cat_slug}/{slug}")
async def entry_detail_page(
    request: Request,
    cat_slug: str,
    slug: str,
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = ContentService(db, container.cache, container.events)
    entry = await svc.repo.get_by_slug(slug)
    is_admin = principal is not None
    if not entry:
        redir = await svc.repo.get_redirect(slug)
        if redir:
            target = await svc.repo.get_by_slug(redir.new_slug)
            if target:
                return RedirectResponse(_entry_url(target), status_code=301)
        raise HTTPException(status_code=404, detail="Article not found")

    if entry.status != "published" and not is_admin:
        raise HTTPException(status_code=404, detail="Article not found")
    if entry.visibility == "admin_only" and not is_admin:
        raise HTTPException(status_code=404, detail="Article not found")

    real_cat_slug = entry.category.slug if entry.category else "uncategorized"
    if cat_slug != real_cat_slug:
        return RedirectResponse(_entry_url(entry), status_code=301)

    gated = entry.visibility == "member" and not is_admin and not request.session.get("member_id")
    a_ctx = {
        "id": entry.id,
        "slug": entry.slug,
        "title": entry.title,
        "desc": entry.description,
        "category": entry.category.name if entry.category else "未分类",
        "category_slug": real_cat_slug,
        "date": entry.created_at.strftime("%Y-%m-%d") if entry.created_at else "",
        "updated": entry.updated_at.strftime("%Y-%m-%d") if entry.updated_at else "",
        "author": entry.author_name,
        "read_time": entry.read_time,
        "views": entry.view_count,
        "cover": entry.cover_image,
        "html": entry.content_html,
        "tags": [{"name": t.name, "slug": t.slug} for t in (entry.tags or [])],
    }

    if gated:
        return await _render_site_page(
            request,
            "gate.html",
            db,
            container,
            principal,
            title=entry.title,
            desc=entry.description,
            canonical=f"{container.settings.site_base_url}{_entry_url(entry)}",
            extra_ctx={"a": a_ctx, "current_path": _entry_url(entry)},
        )

    # Buffer view increment in memory (zero DB write lock on GET!)
    container.view_buffer[entry.id] = container.view_buffer.get(entry.id, 0) + 1

    cat_pairs = await svc.repo.list_categories_with_counts()
    cats = [{"slug": c.slug, "name": c.name, "count": cnt, "url": f"/{c.slug}", "is_series": c.is_series} for c, cnt in cat_pairs]
    _cat_groups, docs_groups = await _build_sidebar_groups(
        svc, cats, include_admin=is_admin, current_slug=entry.slug
    )
    same_cat_entries, _ = await svc.repo.list_entries_paginated(
        page=1, per_page=30, category_slug=real_cat_slug, live_only=True, include_admin=is_admin
    )
    prev_post = None
    next_post = None
    related_cards = []
    for idx, item in enumerate(same_cat_entries):
        if item.slug == entry.slug:
            if idx + 1 < len(same_cat_entries):
                prev_post = {"title": same_cat_entries[idx + 1].title, "url": _entry_url(same_cat_entries[idx + 1])}
            if idx > 0:
                next_post = {"title": same_cat_entries[idx - 1].title, "url": _entry_url(same_cat_entries[idx - 1])}
        elif len(related_cards) < 3:
            related_cards.append(_entry_card(item))

    base = container.settings.site_base_url
    canonical_url = f"{base}{_entry_url(entry)}"
    a_ctx["cover_abs"] = (
        entry.cover_image
        if (entry.cover_image or "").startswith(("http://", "https://"))
        else (f"{base}{entry.cover_image}" if entry.cover_image else "")
    )
    jsonld_article = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "Article",
            "headline": entry.title,
            "description": entry.description,
            "author": {"@type": "Person", "name": entry.author_name},
            "datePublished": entry.created_at.isoformat() if entry.created_at else "",
            "dateModified": entry.updated_at.isoformat() if entry.updated_at else "",
            "mainEntityOfPage": canonical_url,
        },
        ensure_ascii=False,
    )
    jsonld_breadcrumb = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "BreadcrumbList",
            "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": "首页", "item": base},
                {"@type": "ListItem", "position": 2, "name": a_ctx["category"], "item": f"{base}/{real_cat_slug}"},
                {"@type": "ListItem", "position": 3, "name": entry.title, "item": canonical_url},
            ],
        },
        ensure_ascii=False,
    )

    return await _render_site_page(
        request,
        "post.html",
        db,
        container,
        principal,
        title=entry.title,
        desc=entry.description,
        canonical=canonical_url,
        extra_ctx={
            "a": a_ctx,
            "content": entry.content_html,
            "toc": entry.toc_json or [],
            "related": related_cards,
            "rail_cats": docs_groups,
            "docs_groups": docs_groups,
            "prev": prev_post,
            "next": next_post,
            "series_block": None,
            "doc_js": "",
            "tags": a_ctx["tags"],
            "jsonld_article": jsonld_article,
            "jsonld_breadcrumb": jsonld_breadcrumb,
            "jsonld_itemlist": "{}",
        },
    )

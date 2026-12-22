"""Community HTMX Admin Router (Jinja2 templates + explicit CSRF + domain services)."""

from __future__ import annotations

import math
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.deps import AppContainer, get_container, get_db
from dawncms.core.security.csrf import get_or_create_csrf_token, verify_csrf
from dawncms.core.security.rate_limit import get_client_ip
from dawncms.modules.content.models import Entry
from dawncms.modules.content.schemas import EntryCreateIn, EntryUpdateIn
from dawncms.modules.content.service import ContentService
from dawncms.modules.identity.rbac import AuthPrincipal, get_optional_principal
from dawncms.modules.identity.service import IdentityService
from dawncms.modules.site.service import SiteService
from dawncms.modules.theme.settings import CSS_ONLY_SETTINGS, ThemeEditorService, theme_has_draft

_BASE = Path(__file__).parent
_STATIC_DIR = (_BASE / "static").resolve()
templates = Jinja2Templates(directory=str(_BASE / "templates"))

router = APIRouter(prefix="/dadmin", include_in_schema=False)


def _need_login() -> RedirectResponse:
    return RedirectResponse("/dadmin/login", status_code=303)


@router.get("/static/{fname:path}")
async def admin_static(fname: str):
    target = (_STATIC_DIR / fname).resolve()
    if not target.is_relative_to(_STATIC_DIR) or not target.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(str(target), headers={"Cache-Control": "public, max-age=604800"})


@router.get("/login")
async def login_page(request: Request, error: str = "", principal: AuthPrincipal | None = Depends(get_optional_principal)):
    if principal:
        return RedirectResponse("/dadmin", status_code=303)
    return templates.TemplateResponse(
        request,
        "login.html",
        {"csrf_token": get_or_create_csrf_token(request), "error": error},
    )


@router.post("/login")
async def login_submit(
    request: Request,
    username: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(""),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    await verify_csrf(request, csrf_token)
    ip = get_client_ip(request, container.settings.trusted_proxy_set)
    ua = request.headers.get("user-agent", "")
    svc = IdentityService(db, container.settings)

    if await container.rate_limiter.is_blocked("admin_login", ip, limit=5):
        return RedirectResponse("/dadmin/login?error=" + quote("尝试次数过多，请稍后再试"), status_code=303)

    ok, msg, user = await svc.authenticate_user(username, password)
    if not ok or not user:
        await container.rate_limiter.check_and_hit("admin_login", ip, limit=5, window_seconds=900)
        await svc.log_audit("admin.login", actor_name=username, ip=ip, user_agent=ua, ok=False, detail=msg)
        return RedirectResponse("/dadmin/login?error=" + quote("用户名或密码错误"), status_code=303)

    await container.rate_limiter.reset("admin_login", ip)
    request.session.clear()
    request.session["user_id"] = user.id
    request.session["user_pv"] = user.password_version
    request.session["user_exp"] = int(time.time()) + container.settings.session_days * 86400
    get_or_create_csrf_token(request)
    await svc.log_audit("admin.login", actor_id=user.id, actor_name=user.username, ip=ip, user_agent=ua, ok=True)
    return RedirectResponse("/dadmin", status_code=303)


@router.post("/logout")
async def logout_submit(request: Request, csrf_token: str = Form("")):
    await verify_csrf(request, csrf_token)
    request.session.clear()
    return RedirectResponse("/dadmin/login", status_code=303)


@router.get("")
@router.get("/")
async def dashboard(
    request: Request,
    msg: str = "",
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    total = int((await db.execute(select(func.count(Entry.id)))).scalar_one() or 0)
    published = int((await db.execute(select(func.count(Entry.id)).where(Entry.status == "published"))).scalar_one() or 0)
    svc = ContentService(db, container.cache, container.events)
    recent, _ = await svc.repo.list_entries_paginated(page=1, per_page=6, content_type=None, live_only=False)
    site_svc = SiteService(db, container.cache, container.settings)
    active_theme = await site_svc.get_setting("active_theme", "shimo")

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "page_title": "仪表盘",
            "active": "dashboard",
            "user": principal.user,
            "csrf_token": get_or_create_csrf_token(request),
            "msg": msg,
            "recent": recent,
            "stats": {
                "total_entries": total,
                "published_entries": published,
                "plugins_count": len(container.plugins.loaded) if container.plugins else 0,
                "active_theme": active_theme,
            },
        },
    )


@router.get("/entries")
async def entries_list(
    request: Request,
    q: str = "",
    status: str = "",
    msg: str = "",
    page: int = Query(1, ge=1),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    per_page = 20
    svc = ContentService(db, container.cache, container.events)
    items, total = await svc.repo.list_entries_paginated(
        page=page, per_page=per_page, content_type=None, search_q=q or None, status=status or None, live_only=False
    )
    return templates.TemplateResponse(
        request,
        "entries.html",
        {
            "page_title": "内容管理",
            "active": "entries",
            "user": principal.user,
            "csrf_token": get_or_create_csrf_token(request),
            "msg": msg,
            "entries": items,
            "q": q,
            "status": status,
            "total": total,
            "page": page,
            "pages": max(1, math.ceil(total / per_page)),
        },
    )


@router.get("/entries/new")
async def entry_new_page(
    request: Request,
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    svc = ContentService(db, container.cache, container.events)
    cats = [c for c, _ in await svc.repo.list_categories_with_counts()]
    return templates.TemplateResponse(
        request,
        "entry_form.html",
        {
            "page_title": "写新内容",
            "active": "new",
            "user": principal.user,
            "csrf_token": get_or_create_csrf_token(request),
            "entry": None,
            "categories": cats,
            "action": "/dadmin/entries/new",
        },
    )


@router.post("/entries/new")
async def entry_create_submit(
    request: Request,
    title: str = Form(...),
    slug: str = Form(""),
    content_type: str = Form("post"),
    category_id: int | None = Form(None),
    visibility: str = Form("public"),
    status: str = Form("draft"),
    description: str = Form(""),
    content_md: str = Form(""),
    csrf_token: str = Form(""),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    await verify_csrf(request, csrf_token)
    svc = ContentService(db, container.cache, container.events)
    await svc.create_entry(
        EntryCreateIn(
            title=title,
            slug=slug,
            content_type=content_type,
            category_id=category_id,
            visibility=visibility,
            status=status,
            description=description,
            content_md=content_md,
        ),
        author_id=principal.user.id,
        default_author=principal.user.display_name or container.settings.default_author,
    )
    return RedirectResponse("/dadmin/entries?msg=" + quote("内容已创建"), status_code=303)


@router.get("/entries/{entry_id}/edit")
async def entry_edit_page(
    request: Request,
    entry_id: int,
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    svc = ContentService(db, container.cache, container.events)
    entry = await svc.repo.get_by_id(entry_id)
    if not entry:
        return RedirectResponse("/dadmin/entries?msg=" + quote("内容不存在"), status_code=303)
    cats = [c for c, _ in await svc.repo.list_categories_with_counts()]
    return templates.TemplateResponse(
        request,
        "entry_form.html",
        {
            "page_title": f"编辑内容 #{entry.id}",
            "active": "entries",
            "user": principal.user,
            "csrf_token": get_or_create_csrf_token(request),
            "entry": entry,
            "categories": cats,
            "action": f"/dadmin/entries/{entry.id}/edit",
        },
    )


@router.post("/entries/{entry_id}/edit")
async def entry_update_submit(
    request: Request,
    entry_id: int,
    title: str = Form(...),
    slug: str = Form(""),
    content_type: str = Form("post"),
    category_id: int | None = Form(None),
    visibility: str = Form("public"),
    status: str = Form("draft"),
    description: str = Form(""),
    content_md: str = Form(""),
    csrf_token: str = Form(""),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    await verify_csrf(request, csrf_token)
    svc = ContentService(db, container.cache, container.events)
    await svc.update_entry(
        entry_id,
        EntryUpdateIn(
            title=title,
            slug=slug or None,
            content_type=content_type,
            category_id=category_id,
            visibility=visibility,
            status=status,
            description=description,
            content_md=content_md,
        ),
        edited_by=principal.user.username,
    )
    return RedirectResponse("/dadmin/entries?msg=" + quote("已保存"), status_code=303)


@router.post("/entries/{entry_id}/delete")
async def entry_delete_submit(
    request: Request,
    entry_id: int,
    csrf_token: str = Form(""),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    await verify_csrf(request, csrf_token)
    svc = ContentService(db, container.cache, container.events)
    await svc.delete_entry(entry_id)
    return RedirectResponse("/dadmin/entries?msg=" + quote("已删除"), status_code=303)


@router.get("/themes")
async def themes_page(
    request: Request,
    msg: str = "",
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    assert container.themes is not None
    site_svc = SiteService(db, container.cache, container.settings)
    all_cfg = await site_svc.get_all_settings()
    active = all_cfg.get("active_theme") or "shimo"
    editor = ThemeEditorService(db, container.cache, container.settings, container.themes, container.hooks)
    items = []
    for pkg in container.themes.list_all():
        toks = pkg.tokens(container.themes)
        items.append({
            "key": pkg.key,
            "name": pkg.name,
            "version": pkg.meta.get("version", "1.0.0"),
            "description": pkg.meta.get("description", ""),
            "active": pkg.key == active,
            "has_draft": theme_has_draft(pkg, all_cfg),
            "preview_url": editor.preview_url_for(pkg.key),
            "swatch": pkg.meta.get("preview") or [toks["paper"], toks["ink"], toks["accent"]],
        })
    return templates.TemplateResponse(
        request,
        "themes.html",
        {
            "page_title": "主题外观",
            "active": "themes",
            "user": principal.user,
            "csrf_token": get_or_create_csrf_token(request),
            "msg": msg,
            "themes": items,
        },
    )


@router.get("/themes/{theme_key}/edit")
async def theme_editor_page(
    request: Request,
    theme_key: str,
    msg: str = "",
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    assert container.themes is not None
    editor = ThemeEditorService(db, container.cache, container.settings, container.themes, container.hooks)
    try:
        state = await editor.get_editor_state(theme_key)
    except KeyError:
        return RedirectResponse("/dadmin/themes?msg=" + quote("主题不存在"), status_code=303)

    groups: dict[str, list[tuple[str, dict]]] = {}
    for name, spec in state["schema"].items():
        g = str(spec.get("group") or "其他")
        groups.setdefault(g, []).append((name, spec))

    initial_payload = {
        "settings": state["settings"],
        "sections": [
            {"type": s["type"], "enabled": s["enabled"], "settings": s["settings"]}
            for s in state["sections"]
        ],
    }

    return templates.TemplateResponse(
        request,
        "theme_editor.html",
        {
            "page_title": f"可视化定制 · {state['theme']['name']}",
            "active": "themes",
            "user": principal.user,
            "csrf_token": get_or_create_csrf_token(request),
            "msg": msg,
            "theme_key": theme_key,
            "state": state,
            "setting_groups": list(groups.items()),
            "css_settings": CSS_ONLY_SETTINGS,
            "initial_payload": initial_payload,
        },
    )


@router.post("/themes/{theme_key}/publish")
async def theme_publish_submit(
    request: Request,
    theme_key: str,
    csrf_token: str = Form(""),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    await verify_csrf(request, csrf_token)
    assert container.themes is not None
    editor = ThemeEditorService(db, container.cache, container.settings, container.themes, container.hooks)
    try:
        n = await editor.publish_draft(theme_key)
    except KeyError:
        return RedirectResponse("/dadmin/themes?msg=" + quote("主题不存在"), status_code=303)
    return RedirectResponse(f"/dadmin/themes/{theme_key}/edit?msg=" + quote(f"已发布 {n} 项主题更改"), status_code=303)


@router.post("/themes/{theme_key}/discard")
async def theme_discard_submit(
    request: Request,
    theme_key: str,
    csrf_token: str = Form(""),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    await verify_csrf(request, csrf_token)
    assert container.themes is not None
    editor = ThemeEditorService(db, container.cache, container.settings, container.themes, container.hooks)
    try:
        await editor.discard_draft(theme_key)
    except KeyError:
        return RedirectResponse("/dadmin/themes?msg=" + quote("主题不存在"), status_code=303)
    return RedirectResponse(f"/dadmin/themes/{theme_key}/edit?msg=" + quote("已放弃未发布草稿"), status_code=303)


@router.post("/themes/{theme_key}/reset")
async def theme_reset_submit(
    request: Request,
    theme_key: str,
    csrf_token: str = Form(""),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    await verify_csrf(request, csrf_token)
    assert container.themes is not None
    editor = ThemeEditorService(db, container.cache, container.settings, container.themes, container.hooks)
    try:
        await editor.reset_defaults(theme_key)
    except KeyError:
        return RedirectResponse("/dadmin/themes?msg=" + quote("主题不存在"), status_code=303)
    return RedirectResponse(f"/dadmin/themes/{theme_key}/edit?msg=" + quote("已恢复主题默认设置"), status_code=303)


@router.post("/themes/activate")
async def theme_activate_submit(
    request: Request,
    theme_key: str = Form(...),
    csrf_token: str = Form(""),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    await verify_csrf(request, csrf_token)
    site_svc = SiteService(db, container.cache, container.settings)
    await site_svc.set_settings({"active_theme": theme_key})
    return RedirectResponse("/dadmin/themes?msg=" + quote(f"已启用主题 {theme_key}"), status_code=303)


@router.get("/plugins")
async def plugins_page(
    request: Request,
    msg: str = "",
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    assert container.plugins is not None
    site_svc = SiteService(db, container.cache, container.settings)
    all_cfg = await site_svc.get_all_settings()
    items = []
    for pid, lp in container.plugins.loaded.items():
        vals = {}
        if lp.admin_schema:
            for f in lp.admin_schema.fields:
                vals[f.name] = all_cfg.get(f"plugin:{pid}:{f.name}", str(f.default))
        items.append({
            "id": pid,
            "name": lp.manifest.name,
            "version": lp.manifest.version,
            "description": lp.manifest.description,
            "icon": lp.manifest.icon,
            "pro": lp.manifest.pro,
            "status": lp.status,
            "admin_schema": lp.admin_schema,
            "settings": vals,
        })
    return templates.TemplateResponse(
        request,
        "plugins.html",
        {
            "page_title": "插件中心",
            "active": "plugins",
            "user": principal.user,
            "csrf_token": get_or_create_csrf_token(request),
            "msg": msg,
            "plugins": items,
        },
    )


@router.post("/plugins/{plugin_id}/settings")
async def plugin_settings_submit(
    request: Request,
    plugin_id: str,
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    form = await request.form()
    await verify_csrf(request, str(form.get("csrf_token", "")))
    assert container.plugins is not None
    lp = container.plugins.loaded.get(plugin_id)
    if lp and lp.admin_schema:
        updates = {
            f"plugin:{plugin_id}:{f.name}": str(form.get(f.name, ""))
            for f in lp.admin_schema.fields
            if f.name in form
        }
        site_svc = SiteService(db, container.cache, container.settings)
        await site_svc.set_settings(updates)
    return RedirectResponse("/dadmin/plugins?msg=" + quote("插件配置已保存"), status_code=303)


@router.get("/settings")
async def settings_page(
    request: Request,
    msg: str = "",
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    site_svc = SiteService(db, container.cache, container.settings)
    cfg = await site_svc.get_all_settings()
    return templates.TemplateResponse(
        request,
        "settings.html",
        {
            "page_title": "站点与安全设置",
            "active": "settings",
            "user": principal.user,
            "csrf_token": get_or_create_csrf_token(request),
            "msg": msg,
            "site_name": cfg.get("site_name") or container.settings.site_name,
            "site_tagline": cfg.get("site_tagline") or container.settings.site_tagline,
        },
    )


@router.post("/settings")
async def settings_save(
    request: Request,
    site_name: str = Form(...),
    site_tagline: str = Form(""),
    csrf_token: str = Form(""),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    await verify_csrf(request, csrf_token)
    site_svc = SiteService(db, container.cache, container.settings)
    await site_svc.set_settings({"site_name": site_name.strip(), "site_tagline": site_tagline.strip()})
    return RedirectResponse("/dadmin/settings?msg=" + quote("站点配置已保存"), status_code=303)


@router.post("/settings/password")
async def password_save(
    request: Request,
    old_password: str = Form(...),
    new_password: str = Form(...),
    csrf_token: str = Form(""),
    principal: AuthPrincipal | None = Depends(get_optional_principal),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    if not principal:
        return _need_login()
    await verify_csrf(request, csrf_token)
    svc = IdentityService(db, container.settings)
    ok, msg, new_pv = await svc.change_password(principal.user.id, old_password, new_password)
    if ok:
        request.session["user_pv"] = new_pv
    return RedirectResponse("/dadmin/settings?msg=" + quote(msg), status_code=303)

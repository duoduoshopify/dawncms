"""Theme REST API (list, activate, upload, visual editor draft/preview-css/publish/discard/reset/code) & /theme-assets."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.deps import AppContainer, get_container, get_db
from dawncms.modules.identity.rbac import AuthPrincipal, require_perm
from dawncms.modules.site.service import SiteService
from dawncms.modules.theme.loader import ASSET_MIME, THEME_KEY_RE
from dawncms.modules.theme.settings import ThemeEditorService, theme_has_draft

router = APIRouter(tags=["themes"])


class ThemeActivateIn(BaseModel):
    theme_key: str


class ThemeDraftIn(BaseModel):
    settings: dict[str, Any] | None = None
    sections: list[dict[str, Any]] | None = None


class ThemePreviewCssIn(BaseModel):
    settings: dict[str, Any] = Field(default_factory=dict)


class ThemeCodeIn(BaseModel):
    theme_json: str
    vars_json: str = "{}"


def _editor_service(db: AsyncSession, container: AppContainer) -> ThemeEditorService:
    assert container.themes is not None
    return ThemeEditorService(db, container.cache, container.settings, container.themes, container.hooks)


@router.get("/theme-assets/{key}/{rel_path:path}", include_in_schema=False)
async def serve_theme_asset(key: str, rel_path: str, container: AppContainer = Depends(get_container)):
    if not container.themes or not THEME_KEY_RE.match(key or ""):
        raise HTTPException(status_code=404)
    pkg = container.themes.get(key)
    if not pkg:
        raise HTTPException(status_code=404)
    _found_key, target = pkg.find_asset(container.themes, rel_path)
    if not target or target.suffix.lower() not in ASSET_MIME:
        raise HTTPException(status_code=404)
    return FileResponse(
        str(target),
        media_type=ASSET_MIME[target.suffix.lower()],
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/api/v1/admin/themes")
async def list_themes(
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    assert container.themes is not None
    site_svc = SiteService(db, container.cache, container.settings)
    all_cfg = await site_svc.get_all_settings()
    active = all_cfg.get("active_theme") or "shimo"
    editor = _editor_service(db, container)
    items = []
    for pkg in container.themes.list_all():
        tokens = pkg.tokens(container.themes)
        items.append({
            "key": pkg.key,
            "name": pkg.name,
            "description": pkg.meta.get("description", ""),
            "version": pkg.meta.get("version", "1.0.0"),
            "custom": pkg.custom,
            "active": pkg.key == active,
            "has_draft": theme_has_draft(pkg, all_cfg),
            "has_sections": bool(pkg.home_sections_schema()),
            "preview_url": editor.preview_url_for(pkg.key),
            "swatch": pkg.meta.get("preview") or [tokens["paper"], tokens["ink"], tokens["accent"]],
            "settings_schema": pkg.settings_schema(),
        })
    return items


@router.post("/api/v1/admin/themes/activate")
async def activate_theme(
    body: ThemeActivateIn,
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    assert container.themes is not None
    if not container.themes.get(body.theme_key):
        raise HTTPException(status_code=404, detail="Theme not found")
    site_svc = SiteService(db, container.cache, container.settings)
    await site_svc.set_settings({"active_theme": body.theme_key})
    return {"ok": True, "active_theme": body.theme_key}


@router.post("/api/v1/admin/themes/upload")
async def upload_theme_zip(
    file: UploadFile = File(...),
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    container: AppContainer = Depends(get_container),
):
    assert container.themes is not None
    ok, msg = container.themes.install_zip(await file.read())
    if not ok:
        raise HTTPException(status_code=400, detail=msg)
    return {"ok": True, "message": msg}


@router.delete("/api/v1/admin/themes/{theme_key}")
async def delete_custom_theme(
    theme_key: str,
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    container: AppContainer = Depends(get_container),
):
    assert container.themes is not None
    if not container.themes.delete_custom(theme_key):
        raise HTTPException(status_code=400, detail="Only custom installed themes can be deleted")
    return {"ok": True}


@router.get("/api/v1/admin/themes/{theme_key}/editor")
async def get_theme_editor_state(
    theme_key: str,
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    try:
        return await _editor_service(db, container).get_editor_state(theme_key)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/v1/admin/themes/{theme_key}/draft")
async def save_theme_draft(
    theme_key: str,
    body: ThemeDraftIn,
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    try:
        return await _editor_service(db, container).save_draft(
            theme_key,
            settings_values=body.settings,
            sections=body.sections,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/v1/admin/themes/{theme_key}/preview-css")
async def preview_theme_css(
    theme_key: str,
    body: ThemePreviewCssIn,
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    try:
        imports, css = await _editor_service(db, container).compute_preview_css(theme_key, body.settings)
        return {"imports": imports, "css": css}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/v1/admin/themes/{theme_key}/publish")
async def publish_theme_draft(
    theme_key: str,
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    try:
        count = await _editor_service(db, container).publish_draft(theme_key)
        return {"ok": True, "published_count": count}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/v1/admin/themes/{theme_key}/discard")
async def discard_theme_draft(
    theme_key: str,
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    try:
        cleared = await _editor_service(db, container).discard_draft(theme_key)
        return {"ok": True, "cleared": cleared}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/v1/admin/themes/{theme_key}/reset")
async def reset_theme_defaults(
    theme_key: str,
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    try:
        cleared = await _editor_service(db, container).reset_defaults(theme_key)
        return {"ok": True, "cleared": cleared}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/v1/admin/themes/{theme_key}/code")
async def get_theme_code(
    theme_key: str,
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    try:
        return _editor_service(db, container).read_source_json(theme_key)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/api/v1/admin/themes/{theme_key}/code")
async def save_theme_code(
    theme_key: str,
    body: ThemeCodeIn,
    _principal: AuthPrincipal = Depends(require_perm("theme:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    try:
        _editor_service(db, container).save_source_json(theme_key, body.theme_json, body.vars_json)
        return {"ok": True}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid JSON: {exc}") from exc

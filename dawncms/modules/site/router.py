"""Site & Navigation REST API."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.ai_gateway import AI_PROVIDER_PRESETS
from dawncms.core.deps import AppContainer, get_container, get_db
from dawncms.modules.identity.rbac import AuthPrincipal, require_perm
from dawncms.modules.site.schemas import NavLinkIn, NavLinkOut, SiteInfoOut, SiteSettingsUpdate
from dawncms.modules.site.service import SiteService

router = APIRouter(tags=["site"])


@router.get("/api/v1/public/site", response_model=SiteInfoOut)
async def get_public_site_info(
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = SiteService(db, container.cache, container.settings)
    cfg = await svc.get_all_settings()
    return SiteInfoOut(
        site_id=1,
        name=cfg.get("site_name") or container.settings.site_name,
        tagline=cfg.get("site_tagline") or container.settings.site_tagline,
        base_url=container.settings.site_base_url,
        active_theme=cfg.get("active_theme") or "shimo",
        layout_mode=cfg.get("layout_mode") or "boxed",
    )


@router.get("/api/v1/admin/settings")
async def get_admin_settings(
    _principal: AuthPrincipal = Depends(require_perm("site:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = SiteService(db, container.cache, container.settings)
    return await svc.get_all_settings()


@router.patch("/api/v1/admin/settings")
async def update_admin_settings(
    body: SiteSettingsUpdate,
    _principal: AuthPrincipal = Depends(require_perm("site:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = SiteService(db, container.cache, container.settings)
    updates: dict[str, str] = {}
    for field_name in ("site_name", "site_tagline", "layout_mode", "custom_css", "custom_head_code", "custom_body_code"):
        val = getattr(body, field_name)
        if val is not None:
            updates[field_name] = val
    updates.update({k: str(v) for k, v in body.extra.items()})
    return await svc.set_settings(updates)


@router.get("/api/v1/admin/nav", response_model=list[NavLinkOut])
async def list_nav_links(
    _principal: AuthPrincipal = Depends(require_perm("site:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = SiteService(db, container.cache, container.settings)
    return await svc.get_nav_links(active_only=False)


@router.post("/api/v1/admin/nav", response_model=NavLinkOut, status_code=201)
async def create_nav_link(
    body: NavLinkIn,
    _principal: AuthPrincipal = Depends(require_perm("site:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = SiteService(db, container.cache, container.settings)
    return await svc.create_nav_link(body.location, body.label, body.url, body.sort_order, body.is_active)


@router.delete("/api/v1/admin/nav/{link_id}")
async def delete_nav_link(
    link_id: int,
    _principal: AuthPrincipal = Depends(require_perm("site:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = SiteService(db, container.cache, container.settings)
    ok = await svc.delete_nav_link(link_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Nav link not found")
    return {"ok": True}


class AIConfigUpdateIn(BaseModel):
    provider: str = ""
    base_url: str = ""
    api_key: str | None = None
    model: str = ""


@router.get("/api/v1/admin/ai/presets")
async def list_ai_presets(_principal: AuthPrincipal = Depends(require_perm("site:manage"))):
    return AI_PROVIDER_PRESETS


@router.get("/api/v1/admin/ai/config")
async def get_ai_config(
    _principal: AuthPrincipal = Depends(require_perm("site:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = SiteService(db, container.cache, container.settings)
    cfg = await svc.get_all_settings()
    raw_key = cfg.get("ai:api_key", "")
    masked = (raw_key[:4] + "****" + raw_key[-4:]) if len(raw_key) > 8 else ("****" if raw_key else "")
    return {
        "provider": cfg.get("ai:provider", ""),
        "base_url": cfg.get("ai:base_url", ""),
        "model": cfg.get("ai:model", ""),
        "has_api_key": bool(raw_key),
        "api_key_masked": masked,
    }


@router.put("/api/v1/admin/ai/config")
async def update_ai_config(
    body: AIConfigUpdateIn,
    _principal: AuthPrincipal = Depends(require_perm("site:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = SiteService(db, container.cache, container.settings)
    updates = {
        "ai:provider": body.provider.strip(),
        "ai:base_url": body.base_url.strip(),
        "ai:model": body.model.strip(),
    }
    if body.api_key is not None and body.api_key.strip():
        updates["ai:api_key"] = body.api_key.strip()
    await svc.set_settings(updates)
    return {"ok": True}

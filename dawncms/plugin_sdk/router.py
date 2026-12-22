"""Plugin management & Schema-Driven UI settings REST endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.deps import AppContainer, get_container, get_db
from dawncms.modules.identity.rbac import AuthPrincipal, require_perm
from dawncms.modules.site.service import SiteService

router = APIRouter(tags=["plugins"])


class PluginSettingsIn(BaseModel):
    values: dict[str, str | int | bool]


@router.get("/api/v1/admin/plugins")
async def list_plugins(
    _principal: AuthPrincipal = Depends(require_perm("plugin:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    assert container.plugins is not None
    site_svc = SiteService(db, container.cache, container.settings)
    all_settings = await site_svc.get_all_settings()

    out = []
    for pid, lp in container.plugins.loaded.items():
        schema = lp.admin_schema.model_dump() if lp.admin_schema else None
        values = {}
        if lp.admin_schema:
            for field in lp.admin_schema.fields:
                values[field.name] = all_settings.get(f"plugin:{pid}:{field.name}", str(field.default))
        out.append({
            "id": pid,
            "name": lp.manifest.name,
            "version": lp.manifest.version,
            "description": lp.manifest.description,
            "icon": lp.manifest.icon,
            "pro": lp.manifest.pro,
            "status": lp.status,
            "error": lp.error,
            "admin_schema": schema,
            "settings": values,
        })
    return out


@router.put("/api/v1/admin/plugins/{plugin_id}/settings")
async def save_plugin_settings(
    plugin_id: str,
    body: PluginSettingsIn,
    _principal: AuthPrincipal = Depends(require_perm("plugin:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    assert container.plugins is not None
    lp = container.plugins.loaded.get(plugin_id)
    if not lp or not lp.admin_schema:
        raise HTTPException(status_code=404, detail="Plugin schema not found")

    allowed = {f.name for f in lp.admin_schema.fields}
    updates = {
        f"plugin:{plugin_id}:{k}": ("1" if v is True else "0" if v is False else str(v))
        for k, v in body.values.items()
        if k in allowed
    }
    site_svc = SiteService(db, container.cache, container.settings)
    await site_svc.set_settings(updates)
    return {"ok": True, "saved": list(updates.keys())}

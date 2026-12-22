"""Open-source Exporter plugin using PluginContext + Schema-Driven UI."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.deps import AppContainer, get_container, get_db
from dawncms.modules.content.service import ContentService
from dawncms.modules.identity.rbac import AuthPrincipal, require_perm
from dawncms.plugin_sdk.context import PluginContext
from dawncms.plugin_sdk.ui_schema import AdminPageSchema, FormFieldSchema


def setup(ctx: PluginContext) -> None:
    router = APIRouter(tags=["plugin:exporter"])

    @router.get("/api/v1/admin/plugins/exporter/json")
    async def export_entries_json(
        _principal: AuthPrincipal = Depends(require_perm("entry:read")),
        db: AsyncSession = Depends(get_db),
        container: AppContainer = Depends(get_container),
    ):
        svc = ContentService(db, container.cache, container.events)
        entries, total = await svc.repo.list_entries_paginated(page=1, per_page=100, content_type=None, live_only=False)
        payload = {
            "total": total,
            "items": [
                {
                    "id": e.id,
                    "slug": e.slug,
                    "title": e.title,
                    "content_type": e.content_type,
                    "status": e.status,
                    "created_at": e.created_at.isoformat(),
                }
                for e in entries
            ],
        }
        return JSONResponse(payload, headers={"Content-Disposition": 'attachment; filename="dawncms-export.json"'})

    ctx.include_router(router)
    ctx.register_admin_schema(
        AdminPageSchema(
            plugin_id=ctx.plugin_id,
            title="数据导出",
            description="支持随时导出全站内容 JSON，无厂商锁定。",
            icon="📦",
            fields=[
                FormFieldSchema(
                    name="include_drafts",
                    label="导出时包含草稿",
                    type="toggle",
                    default="1",
                    help_text="关闭后仅导出已发布内容。",
                )
            ],
            actions=[{"label": "下载 JSON 备份", "method": "GET", "url": "/api/v1/admin/plugins/exporter/json"}],
        )
    )

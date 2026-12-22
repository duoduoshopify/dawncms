"""Media REST API & safe local upload file serving."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.deps import AppContainer, get_container, get_db
from dawncms.modules.identity.rbac import AuthPrincipal, require_perm
from dawncms.modules.media.service import MediaService

router = APIRouter(tags=["media"])


@router.get("/api/v1/admin/media")
async def list_media(
    limit: int = 80,
    _principal: AuthPrincipal = Depends(require_perm("media:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = MediaService(db, container.storage)
    assets = await svc.list_assets(limit=min(limit, 200))
    return [
        {
            "id": a.id,
            "file_url": a.file_url,
            "thumb_url": a.thumb_url,
            "original_name": a.original_name,
            "mime_type": a.mime_type,
            "size_bytes": a.size_bytes,
            "width": a.width,
            "height": a.height,
            "alt_text": a.alt_text,
            "created_at": a.created_at.isoformat(),
        }
        for a in assets
    ]


@router.post("/api/v1/admin/media/upload", status_code=201)
async def upload_media(
    file: UploadFile = File(...),
    principal: AuthPrincipal = Depends(require_perm("media:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    raw = await file.read()
    svc = MediaService(db, container.storage)
    try:
        asset = await svc.save_uploaded_image(raw, file.filename or "upload", created_by=principal.user.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "id": asset.id,
        "file_url": asset.file_url,
        "thumb_url": asset.thumb_url,
        "width": asset.width,
        "height": asset.height,
        "size_bytes": asset.size_bytes,
    }


@router.delete("/api/v1/admin/media/{asset_id}")
async def delete_media(
    asset_id: int,
    _principal: AuthPrincipal = Depends(require_perm("media:manage")),
    db: AsyncSession = Depends(get_db),
    container: AppContainer = Depends(get_container),
):
    svc = MediaService(db, container.storage)
    ok = await svc.delete_asset(asset_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Media asset not found")
    return {"ok": True}


@router.get("/uploads/{rel_path:path}", include_in_schema=False)
async def serve_upload(rel_path: str, container: AppContainer = Depends(get_container)):
    data = await container.storage.read(rel_path)
    if data is None:
        raise HTTPException(status_code=404, detail="File not found")
    media_type = "image/webp" if rel_path.endswith(".webp") else "application/octet-stream"
    return Response(content=data, media_type=media_type, headers={"Cache-Control": "public, max-age=604800"})

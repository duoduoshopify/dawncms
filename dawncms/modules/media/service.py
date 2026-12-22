"""MediaService: WebP conversion, StorageBackend persistence, SSRF-safe remote fetch, SVG rejection."""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.security.ssrf import validate_outbound_url
from dawncms.core.storage import StorageBackend
from dawncms.modules.media.models import MediaAsset

MAX_IMAGE_BYTES = 8 * 1024 * 1024
ALLOWED_RASTER_FORMATS = {"JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF"}


def _safe_stem(filename: str) -> str:
    stem = Path(filename or "image").stem.lower()
    cleaned = re.sub(r"[^a-z0-9\-]+", "-", stem).strip("-")
    return (cleaned or "image")[:64]


def _process_raster_sync(raw: bytes) -> tuple[bytes, bytes, int, int]:
    """Decode raster image via Pillow (implicitly blocks SVG/script XSS) and output WebP + thumb."""
    img = Image.open(BytesIO(raw))
    if (img.format or "").upper() not in ALLOWED_RASTER_FORMATS:
        raise ValueError(f"Unsupported image format: {img.format}")
    img = img.convert("RGBA") if img.mode in ("RGBA", "LA", "P") else img.convert("RGB")
    if img.width > 1600:
        new_h = max(1, int((1600 / img.width) * img.height))
        img = img.resize((1600, new_h), Image.Resampling.LANCZOS)

    out_buf = BytesIO()
    img.save(out_buf, format="WEBP", quality=82, optimize=True)

    thumb = img.copy()
    thumb.thumbnail((480, 480), Image.Resampling.LANCZOS)
    thumb_buf = BytesIO()
    thumb.save(thumb_buf, format="WEBP", quality=76, optimize=True)

    return out_buf.getvalue(), thumb_buf.getvalue(), img.width, img.height


class MediaService:
    def __init__(self, db: AsyncSession, storage: StorageBackend) -> None:
        self.db = db
        self.storage = storage

    async def save_uploaded_image(
        self,
        raw: bytes,
        original_name: str,
        *,
        created_by: str = "admin",
        site_id: int = 1,
    ) -> MediaAsset:
        if len(raw) > MAX_IMAGE_BYTES:
            raise ValueError("Image exceeds 8MB limit")
        if raw.lstrip()[:120].lower().startswith(b"<svg"):
            raise ValueError("Raw SVG uploads are blocked for XSS security; convert to PNG/WebP")

        webp_bytes, thumb_bytes, width, height = await asyncio.to_thread(_process_raster_sync, raw)
        now = datetime.now(timezone.utc)
        prefix = f"blog/{now.strftime('%Y/%m/%d')}"
        base = f"{_safe_stem(original_name)}-{uuid.uuid4().hex[:8]}"

        main_stored = await self.storage.save(f"{prefix}/{base}.webp", webp_bytes, "image/webp")
        thumb_stored = await self.storage.save(f"{prefix}/{base}_thumb.webp", thumb_bytes, "image/webp")

        asset = MediaAsset(
            site_id=site_id,
            storage_key=main_stored.key,
            thumb_key=thumb_stored.key,
            file_url=main_stored.url,
            thumb_url=thumb_stored.url,
            original_name=(original_name or "image")[:255],
            mime_type="image/webp",
            size_bytes=main_stored.size_bytes,
            width=width,
            height=height,
            alt_text=_safe_stem(original_name).replace("-", " "),
            created_by=created_by[:80],
        )
        self.db.add(asset)
        await self.db.commit()
        await self.db.refresh(asset)
        return asset

    async def fetch_remote_image(self, url: str, *, created_by: str = "localizer", site_id: int = 1) -> MediaAsset:
        """SSRF-protected remote image fetcher (re-validates redirect hops)."""
        current_url = await validate_outbound_url(url)
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=False) as client:
            for _ in range(4):
                resp = await client.get(current_url, headers={"User-Agent": "DawnCMS-MediaFetcher/2.0"})
                if resp.is_redirect and resp.headers.get("location"):
                    next_url = str(resp.next_request.url) if resp.next_request else resp.headers["location"]
                    current_url = await validate_outbound_url(next_url)
                    continue
                resp.raise_for_status()
                content = resp.content
                if len(content) > MAX_IMAGE_BYTES:
                    raise ValueError("Remote image exceeds 8MB limit")
                name = Path(current_url.split("?", 1)[0]).name or "remote-image"
                return await self.save_uploaded_image(content, name, created_by=created_by, site_id=site_id)
        raise ValueError("Too many redirects while fetching remote image")

    async def list_assets(self, limit: int = 80, site_id: int = 1) -> list[MediaAsset]:
        return list(
            (
                await self.db.execute(
                    select(MediaAsset).where(MediaAsset.site_id == site_id).order_by(MediaAsset.id.desc()).limit(limit)
                )
            )
            .scalars()
            .all()
        )

    async def delete_asset(self, asset_id: int, site_id: int = 1) -> bool:
        asset = (
            await self.db.execute(select(MediaAsset).where(MediaAsset.id == asset_id, MediaAsset.site_id == site_id))
        ).scalar_one_or_none()
        if not asset:
            return False
        await self.storage.delete(asset.storage_key)
        if asset.thumb_key:
            await self.storage.delete(asset.thumb_key)
        await self.db.execute(delete(MediaAsset).where(MediaAsset.id == asset_id))
        await self.db.commit()
        return True

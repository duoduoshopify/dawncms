"""StorageBackend abstraction (LocalDisk default + S3/OSS/R2 interface)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(slots=True)
class StoredFile:
    key: str
    url: str
    size_bytes: int
    content_type: str


class StorageBackend(Protocol):
    async def save(self, rel_key: str, data: bytes, content_type: str) -> StoredFile: ...
    async def delete(self, rel_key: str) -> bool: ...
    async def read(self, rel_key: str) -> bytes | None: ...
    def url_for(self, rel_key: str) -> str: ...


class LocalStorage:
    """Safe local disk storage with strict root-boundary enforcement."""

    def __init__(self, root: Path, url_prefix: str = "/uploads") -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.url_prefix = url_prefix.rstrip("/")

    def _resolve_safe(self, rel_key: str) -> Path:
        clean = (rel_key or "").lstrip("/")
        if not clean or ".." in clean.split("/"):
            raise ValueError("Invalid storage key")
        target = (self.root / clean).resolve()
        if not target.is_relative_to(self.root):
            raise ValueError("Storage path escapes root directory")
        return target

    async def save(self, rel_key: str, data: bytes, content_type: str) -> StoredFile:
        target = self._resolve_safe(rel_key)

        def _write() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

        await asyncio.to_thread(_write)
        return StoredFile(
            key=rel_key.lstrip("/"),
            url=self.url_for(rel_key),
            size_bytes=len(data),
            content_type=content_type,
        )

    async def delete(self, rel_key: str) -> bool:
        try:
            target = self._resolve_safe(rel_key)
        except ValueError:
            return False

        def _unlink() -> bool:
            if target.is_file():
                target.unlink()
                return True
            return False

        return await asyncio.to_thread(_unlink)

    async def read(self, rel_key: str) -> bytes | None:
        try:
            target = self._resolve_safe(rel_key)
        except ValueError:
            return None
        return await asyncio.to_thread(target.read_bytes) if target.is_file() else None

    def url_for(self, rel_key: str) -> str:
        return f"{self.url_prefix}/{rel_key.lstrip('/')}"

"""CacheBackend protocol with in-memory TTL default and optional Redis adapter."""

from __future__ import annotations

import json
import time
from typing import Any, Protocol


class CacheBackend(Protocol):
    async def get(self, key: str) -> Any | None: ...
    async def set(self, key: str, value: Any, ttl: int = 300) -> None: ...
    async def delete(self, key: str) -> None: ...
    async def delete_prefix(self, prefix: str) -> int: ...
    async def incr(self, key: str, delta: int = 1, ttl: int = 3600) -> int: ...
    async def close(self) -> None: ...


class MemoryCache:
    """Process-local async cache for zero-dependency single-node deployments."""

    def __init__(self) -> None:
        self._store: dict[str, tuple[Any, float]] = {}

    def _prune(self, key: str) -> bool:
        entry = self._store.get(key)
        if not entry:
            return False
        if entry[1] < time.monotonic():
            self._store.pop(key, None)
            return False
        return True

    async def get(self, key: str) -> Any | None:
        if not self._prune(key):
            return None
        return self._store[key][0]

    async def set(self, key: str, value: Any, ttl: int = 300) -> None:
        self._store[key] = (value, time.monotonic() + max(1, ttl))

    async def delete(self, key: str) -> None:
        self._store.pop(key, None)

    async def delete_prefix(self, prefix: str) -> int:
        keys = [k for k in list(self._store.keys()) if k.startswith(prefix)]
        for k in keys:
            self._store.pop(k, None)
        return len(keys)

    async def incr(self, key: str, delta: int = 1, ttl: int = 3600) -> int:
        if not self._prune(key):
            new_val = delta
            self._store[key] = (new_val, time.monotonic() + max(1, ttl))
            return new_val
        val, exp = self._store[key]
        new_val = int(val) + delta
        self._store[key] = (new_val, exp)
        return new_val

    async def close(self) -> None:
        self._store.clear()


class RedisCache:
    """Multi-worker / enterprise Redis cache adapter (requires `redis` optional extra)."""

    def __init__(self, redis_url: str, namespace: str = "dawncms:") -> None:
        import redis.asyncio as aioredis

        self._client = aioredis.from_url(redis_url, decode_responses=True)
        self._ns = namespace

    def _k(self, key: str) -> str:
        return f"{self._ns}{key}"

    async def get(self, key: str) -> Any | None:
        raw = await self._client.get(self._k(key))
        return json.loads(raw) if raw is not None else None

    async def set(self, key: str, value: Any, ttl: int = 300) -> None:
        await self._client.set(self._k(key), json.dumps(value, ensure_ascii=False), ex=max(1, ttl))

    async def delete(self, key: str) -> None:
        await self._client.delete(self._k(key))

    async def delete_prefix(self, prefix: str) -> int:
        count = 0
        async for key in self._client.scan_iter(match=f"{self._k(prefix)}*"):
            await self._client.delete(key)
            count += 1
        return count

    async def incr(self, key: str, delta: int = 1, ttl: int = 3600) -> int:
        k = self._k(key)
        val = await self._client.incrby(k, delta)
        if val == delta:
            await self._client.expire(k, ttl)
        return int(val)

    async def close(self) -> None:
        await self._client.aclose()


def build_cache(cache_url: str) -> CacheBackend:
    if cache_url and cache_url.startswith(("redis://", "rediss://")):
        return RedisCache(cache_url)
    return MemoryCache()

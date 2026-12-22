"""Trusted-proxy client IP extraction & CacheBackend-backed rate limiting."""

from __future__ import annotations

from fastapi import Request

from dawncms.core.cache import CacheBackend


def get_client_ip(request: Request, trusted_proxies: set[str]) -> str:
    """Only trust X-Forwarded-For when direct peer is in trusted_proxies."""
    peer = request.client.host if request.client else ""
    if peer in trusted_proxies:
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            first = xff.split(",")[0].strip()
            if first:
                return first
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip
    return peer or "unknown"


class RateLimiter:
    """Distributed-friendly rate limiter backed by CacheBackend (Memory or Redis)."""

    def __init__(self, cache: CacheBackend) -> None:
        self._cache = cache

    async def check_and_hit(self, bucket: str, identity: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        """Increment counter; returns (allowed, current_count)."""
        key = f"rl:{bucket}:{identity}"
        count = await self._cache.incr(key, 1, ttl=window_seconds)
        return count <= limit, count

    async def is_blocked(self, bucket: str, identity: str, limit: int) -> bool:
        key = f"rl:{bucket}:{identity}"
        current = await self._cache.get(key)
        return int(current or 0) >= limit

    async def reset(self, bucket: str, identity: str) -> None:
        await self._cache.delete(f"rl:{bucket}:{identity}")

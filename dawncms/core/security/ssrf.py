"""SSRF guard: validates URLs, resolves DNS, blocks private/loopback/metadata IPs."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from urllib.parse import urlparse


class SSRFBlockedError(ValueError):
    """Raised when an outbound URL targets a forbidden scheme or internal network address."""


def _is_forbidden_ip(ip_str: str) -> bool:
    ip = ipaddress.ip_address(ip_str)
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


async def validate_outbound_url(url: str) -> str:
    """Ensure URL is http(s) and every resolved DNS address is globally routable."""
    parsed = urlparse((url or "").strip())
    if parsed.scheme not in {"http", "https"}:
        raise SSRFBlockedError(f"Unsupported URL scheme: {parsed.scheme!r}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise SSRFBlockedError("URL missing hostname")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        raise SSRFBlockedError(f"Forbidden host: {host}")

    # Direct IP literal check first
    try:
        if _is_forbidden_ip(host):
            raise SSRFBlockedError(f"Forbidden IP address: {host}")
        return url
    except ValueError:
        pass

    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise SSRFBlockedError(f"DNS resolution failed for {host}: {exc}") from exc

    if not infos:
        raise SSRFBlockedError(f"No DNS records for {host}")

    for _family, _type, _proto, _canon, sockaddr in infos:
        ip_str = sockaddr[0]
        if _is_forbidden_ip(ip_str):
            raise SSRFBlockedError(f"Resolved IP {ip_str} for {host} is not publicly routable")

    return url

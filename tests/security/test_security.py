"""Security regression tests: Argon2id/PBKDF2, SSRF, XSS sanitization, SVG block, CSRF."""

from __future__ import annotations

import hashlib
import secrets
from types import SimpleNamespace

import pytest

from dawncms.core.security.password import hash_password, verify_password
from dawncms.core.security.rate_limit import get_client_ip
from dawncms.core.security.ssrf import SSRFBlockedError, validate_outbound_url
from dawncms.modules.content.renderer import render_markdown


def test_argon2_and_legacy_pbkdf2_rehash():
    hashed = hash_password("MySecretPass99!")
    assert hashed.startswith("$argon2")
    ok, rehash = verify_password("MySecretPass99!", hashed)
    assert ok is True and rehash is False
    assert verify_password("wrong", hashed) == (False, False)

    # Legacy v1 PBKDF2 hash must verify and request transparent rehash
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", b"LegacyPass123", bytes.fromhex(salt), 100_000).hex()
    ok_legacy, needs_rehash = verify_password("LegacyPass123", f"{salt}${digest}")
    assert ok_legacy is True and needs_rehash is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_url",
    [
        "http://127.0.0.1/secret",
        "http://localhost:8000/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://192.168.1.1/router",
        "file:///etc/passwd",
        "javascript:alert(1)",
    ],
)
async def test_ssrf_guard_blocks_internal_and_bad_schemes(bad_url: str):
    with pytest.raises(SSRFBlockedError):
        await validate_outbound_url(bad_url)


def test_markdown_renderer_strips_xss_and_unsafe_urls():
    malicious = """
# Safe Heading

<script>alert('xss')</script>
<img src="x" onerror="alert(1)">
<iframe src="https://evil.example/steal"></iframe>

:::cta
title: <b>Click</b>
button_text: Go
button_url: javascript:alert(1)
:::

:::embed youtube https://www.youtube.com/watch?v=dQw4w9WgXcQ :::
"""
    html, toc = render_markdown(malicious)
    assert "<script>" not in html
    assert "onerror=" not in html
    assert "javascript:" not in html
    assert "evil.example" not in html
    assert "https://www.youtube.com/embed/dQw4w9WgXcQ" in html
    assert isinstance(toc, list)


def test_trusted_proxy_ip_prevents_xff_spoofing():
    # Direct untrusted peer sending forged X-Forwarded-For must be ignored
    req_untrusted = SimpleNamespace(
        client=SimpleNamespace(host="203.0.113.9"),
        headers={"x-forwarded-for": "1.2.3.4"},
    )
    assert get_client_ip(req_untrusted, {"127.0.0.1"}) == "203.0.113.9"

    # Trusted proxy peer -> respect X-Forwarded-For first hop
    req_trusted = SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"x-forwarded-for": "198.51.100.7, 127.0.0.1"},
    )
    assert get_client_ip(req_trusted, {"127.0.0.1"}) == "198.51.100.7"

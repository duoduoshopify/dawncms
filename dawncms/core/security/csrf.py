"""Session-bound CSRF token utilities for HTML form endpoints."""

from __future__ import annotations

import secrets

from fastapi import HTTPException, Request

CSRF_SESSION_KEY = "_csrf_token"
CSRF_FORM_FIELD = "csrf_token"
CSRF_HEADER_NAME = "x-csrf-token"


def get_or_create_csrf_token(request: Request) -> str:
    token = request.session.get(CSRF_SESSION_KEY)
    if not token or not isinstance(token, str) or len(token) < 32:
        token = secrets.token_urlsafe(32)
        request.session[CSRF_SESSION_KEY] = token
    return token


async def verify_csrf(request: Request, submitted_token: str | None = None) -> None:
    """Validate CSRF token from explicit value, X-CSRF-Token header, or form field."""
    expected = request.session.get(CSRF_SESSION_KEY)
    if not expected:
        raise HTTPException(status_code=403, detail="CSRF session token missing")

    candidate = submitted_token or request.headers.get(CSRF_HEADER_NAME)
    if not candidate:
        try:
            form = await request.form()
            val = form.get(CSRF_FORM_FIELD)
            candidate = str(val) if val is not None else ""
        except Exception:
            candidate = ""

    if not candidate or not secrets.compare_digest(str(expected), str(candidate)):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")

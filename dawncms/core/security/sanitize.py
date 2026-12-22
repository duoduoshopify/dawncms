"""HTML sanitization (nh3) and URL scheme validation to prevent XSS."""

from __future__ import annotations

import re
from urllib.parse import urlparse

import nh3

ALLOWED_TAGS: set[str] = {
    "a", "abbr", "b", "blockquote", "br", "code", "dd", "del", "details", "div", "dl", "dt",
    "em", "figcaption", "figure", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "i", "iframe",
    "img", "ins", "kbd", "li", "mark", "ol", "p", "pre", "s", "section", "small", "span",
    "strong", "sub", "summary", "sup", "table", "tbody", "td", "tfoot", "th", "thead", "tr",
    "u", "ul", "video", "source",
}

ALLOWED_ATTRIBUTES: dict[str, set[str]] = {
    "*": {"class", "id", "title", "data-md-block"},
    "a": {"href", "target"},
    "img": {"src", "alt", "width", "height", "loading"},
    "iframe": {"src", "title", "loading", "allowfullscreen", "width", "height"},
    "video": {"src", "controls", "playsinline", "preload", "poster", "width", "height"},
    "source": {"src", "type"},
    "td": {"colspan", "rowspan", "align"},
    "th": {"colspan", "rowspan", "align"},
    "details": {"open"},
}

ALLOWED_URL_SCHEMES: set[str] = {"http", "https", "mailto"}
_IFRAME_ALLOWED_PREFIXES = ("https://www.youtube.com/embed/", "https://player.bilibili.com/")
_IFRAME_RE = re.compile(r'<iframe\b[^>]*\bsrc="([^"]+)"[^>]*>.*?</iframe>', re.I | re.S)


def is_safe_url(url: str, *, allow_relative: bool = True) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    if allow_relative and raw.startswith("/") and not raw.startswith("//"):
        return True
    if allow_relative and raw.startswith("#"):
        return True
    parsed = urlparse(raw)
    return parsed.scheme.lower() in ALLOWED_URL_SCHEMES


def sanitize_url(url: str, fallback: str = "#") -> str:
    return url.strip() if is_safe_url(url) else fallback


def sanitize_html(html: str) -> str:
    """Clean rendered HTML using nh3 allowlist and restrict iframe sources."""
    cleaned = nh3.clean(
        html or "",
        tags=ALLOWED_TAGS,
        attributes=ALLOWED_ATTRIBUTES,
        url_schemes=ALLOWED_URL_SCHEMES,
        link_rel="noopener noreferrer",
    )

    def _filter_iframe(match: re.Match[str]) -> str:
        src = match.group(1)
        return match.group(0) if src.startswith(_IFRAME_ALLOWED_PREFIXES) else ""

    return _IFRAME_RE.sub(_filter_iframe, cleaned)

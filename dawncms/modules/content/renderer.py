"""Safe Markdown + Custom Block renderer with TOC extraction and nh3 HTML sanitization."""

from __future__ import annotations

import math
import re
from html import escape
from urllib.parse import urlparse

import markdown

from dawncms.core.security.sanitize import sanitize_html, sanitize_url

_HEADING_RE = re.compile(r"<h([234])([^>]*)>(.*?)</h\1>", re.I | re.S)
_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def estimate_read_time(md_content: str) -> str:
    text = re.sub(r"```.*?```", " ", md_content or "", flags=re.S)
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    words = len(re.findall(r"[A-Za-z0-9]+", text))
    minutes = max(1, math.ceil((cjk / 350.0) + (words / 200.0)))
    return f"{minutes}分钟"


def _parse_kv(body: str) -> tuple[dict[str, str], str]:
    kv: dict[str, str] = {}
    lines: list[str] = []
    for line in (body or "").strip().splitlines():
        ls = line.strip()
        m = re.match(r"^(url|title|desc|text|icon|bg|image|author|button_text|button_url)\s*[:：]\s*(.+)$", ls)
        if m and not lines:
            kv[m.group(1)] = m.group(2).strip()
        elif ls:
            lines.append(line)
    return kv, "\n".join(lines).strip()


def _inline_md(text: str) -> str:
    t = escape(text or "")

    def _link(m: re.Match[str]) -> str:
        href = escape(sanitize_url(m.group(2)), quote=True)
        return f'<a href="{href}">{m.group(1)}</a>'

    t = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _link, t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    return t.replace("\n", "<br>")


def _preprocess_blocks(md_content: str) -> str:
    text = md_content or ""

    def repl_cta(m: re.Match[str]) -> str:
        kv, _ = _parse_kv(m.group(1))
        title = escape(kv.get("title", "立即咨询"))
        desc = escape(kv.get("desc", ""))
        btn_text = escape(kv.get("button_text", "查看详情"))
        btn_url = escape(sanitize_url(kv.get("button_url", "/")), quote=True)
        return (
            '\n<div class="md-cta" data-md-block="cta">'
            f'<div class="md-cta-title">{title}</div>'
            f'<div class="md-cta-desc">{desc}</div>'
            f'<a class="md-cta-btn" href="{btn_url}">{btn_text}</a>'
            "</div>\n"
        )

    def repl_callout(m: re.Match[str]) -> str:
        kv, body = _parse_kv(m.group(1))
        icon = escape(kv.get("icon", "💡"))
        return (
            '\n<div class="md-card md-callout">'
            f'<div class="md-callout-icon">{icon}</div>'
            f'<div class="md-callout-content">{_inline_md(body)}</div>'
            "</div>\n"
        )

    def repl_toggle(m: re.Match[str]) -> str:
        kv, body = _parse_kv(m.group(1))
        title = escape(kv.get("title", "展开"))
        return (
            '\n<details class="md-card md-toggle">'
            f"<summary>{title}</summary>"
            f'<div class="md-toggle-content">{_inline_md(body)}</div>'
            "</details>\n"
        )

    def repl_button(m: re.Match[str]) -> str:
        kv, body = _parse_kv(m.group(1))
        label = escape(kv.get("text") or body or "查看")
        href = escape(sanitize_url(kv.get("url", "#")), quote=True)
        return f'\n<div class="md-card md-button"><a href="{href}" class="md-button-btn">{label}</a></div>\n'

    def repl_bookmark(m: re.Match[str]) -> str:
        kv, _ = _parse_kv(m.group(1))
        raw_url = sanitize_url(kv.get("url", ""), fallback="")
        if not raw_url:
            return "\n"
        href = escape(raw_url, quote=True)
        title = escape(kv.get("title") or raw_url)
        desc = escape(kv.get("desc", ""))
        img = escape(sanitize_url(kv.get("image", ""), fallback=""), quote=True)
        domain = escape(urlparse(raw_url).netloc)
        return (
            '\n<figure class="md-card md-bookmark">'
            f'<a class="md-bookmark-container" href="{href}" target="_blank" rel="noopener noreferrer">'
            f'<div class="md-bookmark-content"><div class="md-bookmark-title">{title}</div>'
            + (f'<div class="md-bookmark-desc">{desc}</div>' if desc else "")
            + f'<div class="md-bookmark-meta"><span class="md-bookmark-domain">{domain}</span></div></div>'
            + (f'<div class="md-bookmark-thumb"><img src="{img}" alt="" loading="lazy"></div>' if img else "")
            + "</a></figure>\n"
        )

    def repl_embed(m: re.Match[str]) -> str:
        provider = (m.group(1) or "").strip().lower()
        raw_url = (m.group(2) or "").strip()
        if provider == "youtube":
            yt = re.search(r"(?:v=|youtu\.be/)([A-Za-z0-9_-]{6,20})", raw_url)
            if yt:
                vid = yt.group(1)
                return (
                    '\n<div class="md-embed" data-md-block="youtube">'
                    f'<iframe src="https://www.youtube.com/embed/{vid}" title="YouTube" loading="lazy" allowfullscreen></iframe>'
                    "</div>\n"
                )
        if provider == "video":
            safe = escape(sanitize_url(raw_url, fallback=""), quote=True)
            if safe:
                return f'\n<div class="md-embed" data-md-block="self-video"><video controls playsinline preload="metadata" src="{safe}"></video></div>\n'
        return "\n"

    text = re.sub(r":::cta\s+([\s\S]*?):::", repl_cta, text, flags=re.M)
    text = re.sub(r":::callout\s+([\s\S]*?):::", repl_callout, text, flags=re.M)
    text = re.sub(r":::toggle\s+([\s\S]*?):::", repl_toggle, text, flags=re.M)
    text = re.sub(r":::button\s+([\s\S]*?):::", repl_button, text, flags=re.M)
    text = re.sub(r":::bookmark\s+([\s\S]*?):::", repl_bookmark, text, flags=re.M)
    text = re.sub(r":::embed\s+(youtube|video)\s+([^\n]+)\s+:::", repl_embed, text, flags=re.M)
    return text


def render_markdown(md_content: str) -> tuple[str, list[dict]]:
    """Render Markdown -> sanitized HTML + structured TOC items (for pre-rendering on save)."""
    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "attr_list", "nl2br", "sane_lists"]
    )
    raw_html = md.convert(_preprocess_blocks(md_content or ""))
    clean_html = sanitize_html(raw_html)

    toc: list[dict] = []
    idx = 0

    def _add_anchor(match: re.Match[str]) -> str:
        nonlocal idx
        level = int(match.group(1))
        attrs = match.group(2) or ""
        inner = match.group(3) or ""
        plain = _TAG_STRIP_RE.sub("", inner).strip()
        idx += 1
        hid = f"h-{idx}"
        toc.append({"id": hid, "anchor": hid, "level": str(level), "text": plain})
        if 'id="' in attrs:
            return match.group(0)
        return f'<h{level} id="{hid}"{attrs}>{inner}</h{level}>'

    html_with_ids = _HEADING_RE.sub(_add_anchor, clean_html)
    wrapped = f'<div class="prose max-w-none">{html_with_ids}</div>'
    return wrapped, toc

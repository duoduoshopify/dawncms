"""Pure, async-safe ThemeRenderer (receives pre-fetched site settings; zero DB I/O during render)."""

from __future__ import annotations

import time
from typing import Any

from dawncms.core.hooks import HookRegistry
from dawncms.modules.theme.loader import DEFAULT_THEME_KEY, ThemePackage, ThemeRegistry
from dawncms.modules.theme.settings import (
    build_theme_settings_css,
    resolve_home_sections,
    resolve_theme_settings,
)

LAYOUT_BASE_CSS = """
:root{--site-container-max:1200px;--article-container-max:760px;--site-gutter:24px}
.site-container{width:100%;max-width:var(--site-container-max);margin-inline:auto}
.article-container{width:100%;max-width:var(--article-container-max);margin-inline:auto}
"""

# Same-origin postMessage listener injected ONLY in signed theme preview mode
PREVIEW_BRIDGE_JS = """<script>
(function(){
  window.addEventListener('message', function(e){
    if (e.origin !== window.location.origin) return;
    var d = e.data || {};
    if (d.type !== 'dawn-theme-preview') return;
    var el = document.getElementById('dawn-preview-override');
    if (!el) {
      el = document.createElement('style');
      el.id = 'dawn-preview-override';
      document.head.appendChild(el);
    }
    el.textContent = (d.imports ? d.imports + '\\n' : '') + (d.css || '');
  });
})();
</script>"""


def build_layout_css(mode: str) -> str:
    if mode == "full":
        return LAYOUT_BASE_CSS + (
            "@media (min-width:1400px){"
            "body.layout-full{--site-container-max:1560px}"
            "body .max-w-\\[1200px\\],body .max-w-\\[1366px\\]{max-width:1560px}"
            "body .article-grid{grid-template-columns:280px minmax(0,1fr) 260px;gap:40px}"
            "body .article-grid .doc-main{max-width:none}"
            "body .article-grid .doc-content{font-size:1.12rem}"
            "}"
        )
    if mode == "wide":
        return LAYOUT_BASE_CSS + (
            "body.layout-wide{--site-container-max:none}"
            "body .max-w-\\[1200px\\],body .max-w-\\[1366px\\]{max-width:none}"
        )
    return LAYOUT_BASE_CSS


def build_theme_css(
    pkg: ThemePackage,
    registry: ThemeRegistry,
    theme_settings: dict[str, str] | None = None,
) -> str:
    tokens = pkg.tokens(registry)
    root_vars = ";".join(f"--{k.replace('_', '-')}:{v}" for k, v in tokens.items())
    extra = pkg.style_css(registry)
    css = f":root{{{root_vars}}}"
    if extra:
        css += "\n" + extra

    imports, overrides = build_theme_settings_css(theme_settings or {})
    if imports:
        css = imports + "\n" + css
    if overrides:
        css += "\n" + overrides
    return css


def render_theme_template(
    registry: ThemeRegistry,
    template_name: str,
    *,
    theme_key: str,
    site_settings: dict[str, str],
    hooks: HookRegistry | None = None,
    lang: str = "",
    preview: bool = False,
    context: dict[str, Any],
) -> str:
    pkg = registry.resolve_active(theme_key)
    try:
        tpl = registry.env_for(pkg).get_template(template_name)
    except Exception:
        pkg = registry.resolve_active(DEFAULT_THEME_KEY)
        tpl = registry.env_for(pkg).get_template(template_name)

    def _chain_text(rel: str) -> str:
        _, f = pkg.find_asset(registry, rel)
        return f.read_text(encoding="utf-8") if f else ""

    def _asset_url(rel: str, fallback: str = "") -> str:
        k, f = pkg.find_asset(registry, rel)
        if not f or not k:
            return fallback
        v = str(pkg.meta.get("version") or "").strip()
        return f"/theme-assets/{k}/{rel}" + (f"?v={v}" if v else "")

    locale_table = registry.load_locale(pkg, lang) if (lang and not lang.startswith("zh-CN")) else {}

    def _t(key: str, default: str = "") -> str:
        return locale_table.get(key) or default or key

    resolved_settings = resolve_theme_settings(pkg, site_settings, preview=preview)
    sections = resolve_home_sections(pkg, site_settings, hooks, preview=preview, render_plugins=True)
    layout_mode = site_settings.get("layout_mode", "boxed")
    page_width = resolved_settings.get("page_width", "Page width")

    global_js = str(context.get("global_js") or "")
    if preview:
        global_js = (global_js + "\n" + PREVIEW_BRIDGE_JS).strip()

    merged_ctx: dict[str, Any] = {
        "year": time.strftime("%Y"),
        "html_lang": lang or "zh-CN",
        "home_url": "/",
        "search_action": "/search",
        "theme_key": pkg.key,
        "theme_css": build_theme_css(pkg, registry, resolved_settings),
        "theme_js": pkg.scripts_js(registry),
        "base_css": _chain_text("core/base.css") + "\n" + _chain_text("core/list.css"),
        "doc_css": _chain_text("core/doc.css"),
        "layout_css": build_layout_css(layout_mode),
        "layout_mode": layout_mode,
        "page_width": page_width,
        "logo_url": _asset_url("img/logo.svg", "/static/logo.svg"),
        "theme_settings": resolved_settings,
        "home_sections": sections,
        "custom_css": site_settings.get("custom_css", ""),
        "custom_head": site_settings.get("custom_head_code", ""),
        "custom_body": site_settings.get("custom_body_code", ""),
        "og_locale": "zh_CN",
        "og_locale_alternates": [],
        "t": _t,
    }
    merged_ctx.update(context)
    merged_ctx["global_js"] = global_js
    return tpl.render(**merged_ctx)

"""Theme visual customization: schema validation, CSS derivation, home_sections, and async draft/publish service."""

from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from dawncms.core.cache import CacheBackend
from dawncms.core.config import Settings
from dawncms.core.hooks import HookRegistry
from dawncms.modules.site.service import SiteService
from dawncms.modules.theme.loader import ThemePackage, ThemeRegistry

# Settings that only affect CSS tokens/fonts and can be hot-patched via iframe postMessage (zero reload)
CSS_ONLY_SETTINGS: frozenset[str] = frozenset({
    "accent_color",
    "dark_theme_accent_color",
    "body_font",
    "headings_font",
})

FONT_STACKS: dict[str, tuple[str, str]] = {
    "System sans-serif": ("", "ui-sans-serif,system-ui,-apple-system,'Segoe UI',Roboto,'PingFang SC','Hiragino Sans GB','Microsoft YaHei',sans-serif"),
    "Inter": ("Inter", "'Inter',ui-sans-serif,system-ui,'PingFang SC','Microsoft YaHei',sans-serif"),
    "Roboto": ("Roboto", "'Roboto',ui-sans-serif,system-ui,'PingFang SC','Microsoft YaHei',sans-serif"),
    "Raleway": ("Raleway", "'Raleway',ui-sans-serif,system-ui,'PingFang SC','Microsoft YaHei',sans-serif"),
    "Montserrat": ("Montserrat", "'Montserrat',ui-sans-serif,system-ui,'PingFang SC','Microsoft YaHei',sans-serif"),
    "Nunito Sans": ("Nunito Sans", "'Nunito Sans',ui-sans-serif,system-ui,'PingFang SC','Microsoft YaHei',sans-serif"),
    "Work Sans": ("Work Sans", "'Work Sans',ui-sans-serif,system-ui,'PingFang SC','Microsoft YaHei',sans-serif"),
    "Source Sans 3": ("Source Sans 3", "'Source Sans 3',ui-sans-serif,system-ui,'PingFang SC','Microsoft YaHei',sans-serif"),
    "System serif": ("", "ui-serif,Georgia,'Songti SC','SimSun',serif"),
    "Roboto Serif": ("Roboto Serif", "'Roboto Serif',ui-serif,Georgia,'Songti SC',serif"),
    "Source Serif 4": ("Source Serif 4", "'Source Serif 4',ui-serif,Georgia,'Songti SC',serif"),
    "Playfair Display": ("Playfair Display", "'Playfair Display',ui-serif,Georgia,'Songti SC',serif"),
}

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3}([0-9a-fA-F]{3})?$")


def _hex_to_rgb(v: str) -> tuple[int, int, int] | None:
    h = (v or "").lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return None
    try:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return None


def _hex_mix(v: str, target: tuple[int, int, int] = (255, 255, 255), t: float = 0.35) -> str:
    rgb = _hex_to_rgb(v)
    if not rgb:
        return ""
    return "#%02x%02x%02x" % tuple(max(0, min(255, round(c + (tc - c) * t))) for c, tc in zip(rgb, target))


def validate_setting_value(spec: dict[str, Any], raw: Any) -> tuple[str, bool]:
    """Validate and normalize a single theme setting according to its theme.json schema."""
    t = spec.get("type")
    if t == "toggle":
        v = "1" if str(raw).strip().lower() in ("1", "true", "on") or raw is True or raw == 1 else "0"
        return v, True

    v = str("" if raw is None else raw).strip()
    if t == "select":
        options = [str(o) for o in (spec.get("options") or [])]
        if v not in options:
            v = str(spec.get("default", ""))
    elif t == "color":
        if not _HEX_COLOR_RE.match(v):
            v = str(spec.get("default", ""))
    elif t == "image":
        if v and not (v.startswith("/") or v.startswith("http://") or v.startswith("https://")):
            return v, False
        v = v[:1000]
    elif t == "range":
        try:
            n = float(v)
            lo = float(spec.get("min", 0))
            hi = float(spec.get("max", 100))
            v = str(int(max(lo, min(hi, n))))
        except (TypeError, ValueError):
            v = str(spec.get("default", spec.get("min", 0)))
    elif t == "textarea":
        v = v[:5000]
    else:
        v = v[:500]
    return v, True


def build_theme_settings_css(values: dict[str, str]) -> tuple[str, str]:
    """Derive (@import rules, :root / html.dark override CSS) from resolved theme settings."""
    if not values:
        return "", ""

    imports: list[str] = []
    seen_fonts: set[str] = set()
    root_rules: list[str] = []
    dark_rules: list[str] = []

    for opt, css_var in ((values.get("body_font"), "--doc-font"), (values.get("headings_font"), "--serif")):
        stack = FONT_STACKS.get(opt or "")
        if stack:
            gf_name, css_family = stack
            if gf_name and gf_name not in seen_fonts:
                seen_fonts.add(gf_name)
                imports.append(
                    f"@import url('https://fonts.googleapis.com/css2?family={gf_name.replace(' ', '+')}:ital,wght@0,400..900;1,400..900&display=swap');"
                )
            root_rules.append(f"{css_var}:{css_family}")

    accent = (values.get("accent_color") or "").strip()
    rgb = _hex_to_rgb(accent)
    if accent and rgb:
        root_rules.append(f"--accent:{accent}")
        root_rules.append(f"--accent-rgb:{rgb[0]},{rgb[1]},{rgb[2]}")
        root_rules.append("--accent-deep:color-mix(in srgb, var(--accent) 82%, black)")
        root_rules.append("--accent-soft:color-mix(in srgb, var(--accent) 8%, var(--paper))")

        dark_accent = (values.get("dark_theme_accent_color") or "").strip()
        drgb = _hex_to_rgb(dark_accent)
        if dark_accent and drgb and dark_accent.lower() != "#000000":
            dark_rules.append(f"--accent:{dark_accent}")
            dark_rules.append(f"--accent-rgb:{drgb[0]},{drgb[1]},{drgb[2]}")
        else:
            lit = _hex_mix(accent, (255, 255, 255), 0.35)
            lrgb = _hex_to_rgb(lit)
            if lit and lrgb:
                dark_rules.append(f"--accent:{lit}")
                dark_rules.append(f"--accent-rgb:{lrgb[0]},{lrgb[1]},{lrgb[2]}")
        dark_rules.append("--accent-deep:color-mix(in srgb, var(--accent) 82%, black)")
        dark_rules.append("--accent-soft:color-mix(in srgb, var(--accent) 14%, transparent)")

    css = ""
    if root_rules:
        css += ":root{" + ";".join(root_rules) + "}"
    if dark_rules:
        css += "html.dark{" + ";".join(dark_rules) + "}"
    return "\n".join(imports), css


def resolve_theme_settings(pkg: ThemePackage, site_settings: dict[str, str], *, preview: bool = False) -> dict[str, str]:
    """Resolve effective theme settings; in preview mode, draft overrides live."""
    out: dict[str, str] = {}
    for name, spec in pkg.settings_schema().items():
        live_key = f"theme_{pkg.key}_set_{name}"
        draft_key = f"theme_{pkg.key}_draft_{name}"
        val = site_settings[live_key] if live_key in site_settings else str(spec.get("default", ""))
        if preview and draft_key in site_settings:
            val = site_settings[draft_key]
        out[name] = val
    return out


def section_specs_with_plugins(pkg: ThemePackage, hooks: HookRegistry | None = None) -> tuple[dict[str, dict[str, Any]], set[str]]:
    """Merge theme's home_sections schema with plugin-registered home_section_types."""
    specs: dict[str, dict[str, Any]] = {s["type"]: s for s in pkg.home_sections_schema()}
    theme_types = set(specs)
    if hooks:
        for res in hooks.collect_sync("home_section_types"):
            if isinstance(res, list):
                for s in res:
                    if isinstance(s, dict) and s.get("type") and s["type"] not in specs:
                        specs[s["type"]] = s
    return specs, theme_types


def resolve_home_sections(
    pkg: ThemePackage,
    site_settings: dict[str, str],
    hooks: HookRegistry | None = None,
    *,
    preview: bool = False,
    render_plugins: bool = True,
) -> list[dict[str, Any]]:
    """Return ordered list of home sections with merged settings (and rendered plugin HTML if applicable)."""
    specs, theme_types = section_specs_with_plugins(pkg, hooks)
    if not specs:
        return []

    live_key = f"theme_{pkg.key}_sections"
    draft_key = f"theme_{pkg.key}_sections_draft"
    raw = site_settings.get(draft_key, "") if (preview and draft_key in site_settings) else site_settings.get(live_key, "")

    saved: list[dict[str, Any]] = []
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                saved = [s for s in parsed if isinstance(s, dict)]
        except Exception:
            saved = []

    saved_map = {s.get("type"): s for s in saved if s.get("type") in specs}
    order = [s["type"] for s in saved if s.get("type") in specs]
    order += [t for t in specs if t not in order]

    out: list[dict[str, Any]] = []
    for sec_type in order:
        spec = specs[sec_type]
        sv = saved_map.get(sec_type) or {}
        stored = sv.get("settings") or {}
        merged = {
            name: str(stored.get(name, sspec.get("default", "")))
            for name, sspec in (spec.get("settings") or {}).items()
        }
        sec: dict[str, Any] = {
            "type": sec_type,
            "label": str(spec.get("label") or sec_type),
            "enabled": bool(sv.get("enabled", True)),
            "settings": merged,
            "schema": spec.get("settings") or {},
        }
        if render_plugins and sec_type not in theme_types and hooks:
            for res in hooks.collect_sync("render_section", section={"type": sec_type, "settings": merged}):
                if isinstance(res, str) and res:
                    sec["html"] = res
                    break
        out.append(sec)
    return out


def theme_has_draft(pkg: ThemePackage, site_settings: dict[str, str]) -> bool:
    if f"theme_{pkg.key}_sections_draft" in site_settings:
        return True
    prefix = f"theme_{pkg.key}_draft_"
    return any(k.startswith(prefix) for k in site_settings)


class ThemeEditorService:
    """Async service backing both REST API, HTMX Admin, and Pro React SPA visual theme editor."""

    def __init__(
        self,
        db: AsyncSession,
        cache: CacheBackend,
        settings: Settings,
        registry: ThemeRegistry,
        hooks: HookRegistry | None = None,
    ) -> None:
        self.site_svc = SiteService(db, cache, settings)
        self.registry = registry
        self.hooks = hooks

    def _require_pkg(self, theme_key: str) -> ThemePackage:
        pkg = self.registry.get(theme_key)
        if not pkg:
            raise KeyError(f"Theme '{theme_key}' not found")
        return pkg

    def preview_url_for(self, theme_key: str) -> str:
        sig = self.registry.preview_signature(theme_key)
        return f"/?__theme_preview={theme_key}&__sig={sig}"

    async def get_editor_state(self, theme_key: str) -> dict[str, Any]:
        pkg = self._require_pkg(theme_key)
        all_cfg = await self.site_svc.get_all_settings()
        active_theme = all_cfg.get("active_theme") or "shimo"
        tokens = pkg.tokens(self.registry)
        resolved_settings = resolve_theme_settings(pkg, all_cfg, preview=True)
        sections = resolve_home_sections(pkg, all_cfg, self.hooks, preview=True, render_plugins=False)
        return {
            "theme": {
                "key": pkg.key,
                "name": pkg.name,
                "description": pkg.meta.get("description", ""),
                "version": pkg.meta.get("version", "1.0.0"),
                "custom": pkg.custom,
                "active": pkg.key == active_theme,
                "swatch": pkg.meta.get("preview") or [tokens["paper"], tokens["ink"], tokens["accent"]],
            },
            "schema": pkg.settings_schema(),
            "settings": resolved_settings,
            "sections": sections,
            "has_draft": theme_has_draft(pkg, all_cfg),
            "preview_url": self.preview_url_for(pkg.key),
            "css_settings": sorted(CSS_ONLY_SETTINGS),
            "layout_mode": all_cfg.get("layout_mode", "boxed"),
        }

    async def save_draft(
        self,
        theme_key: str,
        *,
        settings_values: dict[str, Any] | None = None,
        sections: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        pkg = self._require_pkg(theme_key)
        updates: dict[str, str] = {}
        skipped: list[str] = []

        if isinstance(settings_values, dict):
            schema = pkg.settings_schema()
            for name, spec in schema.items():
                if name not in settings_values:
                    continue
                val, ok = validate_setting_value(spec, settings_values.get(name))
                if not ok:
                    skipped.append(name)
                    continue
                updates[f"theme_{pkg.key}_draft_{name}"] = val

        if isinstance(sections, list):
            specs, _ = section_specs_with_plugins(pkg, self.hooks)
            if specs:
                clean: list[dict[str, Any]] = []
                seen: set[str] = set()
                for item in sections:
                    if not isinstance(item, dict):
                        continue
                    sec_type = str(item.get("type") or "")
                    if sec_type not in specs or sec_type in seen:
                        continue
                    seen.add(sec_type)
                    spec = specs[sec_type]
                    sec_settings: dict[str, str] = {}
                    raw_sec_settings = item.get("settings") if isinstance(item.get("settings"), dict) else {}
                    for sname, sspec in (spec.get("settings") or {}).items():
                        sv, _ok = validate_setting_value(sspec, raw_sec_settings.get(sname, sspec.get("default", "")))
                        sec_settings[sname] = sv
                    clean.append({
                        "type": sec_type,
                        "enabled": bool(item.get("enabled", True)),
                        "settings": sec_settings,
                    })
                updates[f"theme_{pkg.key}_sections_draft"] = json.dumps(clean, ensure_ascii=False)

        all_cfg = await self.site_svc.set_settings(updates)
        resolved = resolve_theme_settings(pkg, all_cfg, preview=True)
        imports, css = build_theme_settings_css(resolved)
        return {
            "ok": True,
            "skipped": skipped,
            "has_draft": theme_has_draft(pkg, all_cfg),
            "imports": imports,
            "css": css,
        }

    async def compute_preview_css(self, theme_key: str, settings_override: dict[str, Any]) -> tuple[str, str]:
        pkg = self._require_pkg(theme_key)
        all_cfg = await self.site_svc.get_all_settings()
        merged = resolve_theme_settings(pkg, all_cfg, preview=True)
        schema = pkg.settings_schema()
        for name, spec in schema.items():
            if name in settings_override:
                val, ok = validate_setting_value(spec, settings_override.get(name))
                if ok:
                    merged[name] = val
        return build_theme_settings_css(merged)

    async def publish_draft(self, theme_key: str) -> int:
        pkg = self._require_pkg(theme_key)
        all_cfg = await self.site_svc.get_all_settings()
        updates: dict[str, str] = {}

        for name in pkg.settings_schema():
            dkey = f"theme_{pkg.key}_draft_{name}"
            if dkey in all_cfg:
                updates[f"theme_{pkg.key}_set_{name}"] = all_cfg[dkey]

        sec_dkey = f"theme_{pkg.key}_sections_draft"
        if sec_dkey in all_cfg:
            updates[f"theme_{pkg.key}_sections"] = all_cfg[sec_dkey]

        if updates:
            await self.site_svc.set_settings(updates)
        await self.discard_draft(theme_key)
        return len(updates)

    async def discard_draft(self, theme_key: str) -> int:
        pkg = self._require_pkg(theme_key)
        n1 = await self.site_svc.delete_settings_by_prefix(f"theme_{pkg.key}_draft_")
        n2 = await self.site_svc.delete_settings_by_prefix(f"theme_{pkg.key}_sections_draft")
        return n1 + n2

    async def reset_defaults(self, theme_key: str) -> int:
        pkg = self._require_pkg(theme_key)
        n1 = await self.site_svc.delete_settings_by_prefix(f"theme_{pkg.key}_set_")
        n2 = await self.site_svc.delete_settings_by_prefix(f"theme_{pkg.key}_draft_")
        n3 = await self.site_svc.delete_settings_by_prefix(f"theme_{pkg.key}_sections")
        return n1 + n2 + n3

    def read_source_json(self, theme_key: str) -> dict[str, str]:
        pkg = self._require_pkg(theme_key)
        tf = pkg.path / "theme.json"
        vf = pkg.path / "vars.json"
        return {
            "theme_json": tf.read_text(encoding="utf-8") if tf.is_file() else "{}",
            "vars_json": vf.read_text(encoding="utf-8") if vf.is_file() else "{}",
        }

    def save_source_json(self, theme_key: str, theme_json_raw: str, vars_json_raw: str) -> None:
        pkg = self._require_pkg(theme_key)
        parsed_theme = json.loads(theme_json_raw)
        parsed_vars = json.loads(vars_json_raw)
        if not isinstance(parsed_theme, dict) or not isinstance(parsed_vars, dict):
            raise ValueError("theme.json and vars.json must be JSON objects")
        if str(parsed_theme.get("key") or pkg.key).strip().lower() != pkg.key:
            raise ValueError("Cannot change theme key inside theme.json")

        tf = pkg.path / "theme.json"
        vf = pkg.path / "vars.json"
        if tf.is_file():
            (pkg.path / "theme.json.bak").write_text(tf.read_text(encoding="utf-8"), encoding="utf-8")
        if vf.is_file():
            (pkg.path / "vars.json.bak").write_text(vf.read_text(encoding="utf-8"), encoding="utf-8")

        tf.write_text(json.dumps(parsed_theme, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        vf.write_text(json.dumps(parsed_vars, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self.registry.reload()

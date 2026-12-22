"""ThemePackage discovery, extends inheritance chain, Zip installer, and preview signing."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any

from jinja2 import FileSystemLoader
from jinja2.sandbox import SandboxedEnvironment

DEFAULT_THEME_KEY = "shimo"
THEME_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
ALLOWED_ZIP_SUFFIXES = {
    ".json", ".html", ".css", ".js", ".md", ".txt", ".svg", ".png", ".jpg", ".jpeg",
    ".webp", ".gif", ".ico", ".woff", ".woff2", ".ttf", ".otf",
}
ASSET_MIME = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".json": "application/json; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}

DEFAULT_TOKENS: dict[str, str] = {
    "paper": "#f8f6f1", "card": "#fffdf9", "wash": "#f0ede5",
    "ink": "#23211d", "ink_soft": "#3a372f", "ink_2": "#5a554a",
    "muted": "#8a857a", "faint": "#a8a398", "ghost": "#c6c1b5",
    "hairline": "#e5e1d6", "hairline_soft": "#efece3", "hairline_strong": "#cfc9ba",
    "accent": "#b4362e", "accent_deep": "#93291f", "accent_soft": "#f7ebe9",
    "accent_rgb": "180,54,46", "ink_rgb": "35,33,29", "muted_rgb": "138,133,122",
    "serif": "'Noto Serif SC','Songti SC','SimSun',Georgia,serif",
    "doc_font": "'Noto Serif SC','Songti SC',Georgia,serif",
    "code_bg": "#efece3", "code_text": "#8a2f28",
    "hl_yellow": "#efe7c8", "hl_green": "#dfe8d8", "hl_red": "#f0dcd8", "hl_purple": "#e6def0",
    "tag_bg": "#f0ede5", "tag_text": "#6b675e",
}


class ThemePackage:
    def __init__(self, key: str, path: Path, meta: dict[str, Any], *, custom: bool = False) -> None:
        self.key = key
        self.path = path
        self.meta = meta
        self.name = str(meta.get("name") or key)
        self.parent_key: str | None = meta.get("extends") or None
        self.custom = custom

    def chain(self, registry: ThemeRegistry) -> list[ThemePackage]:
        out, seen, cur = [], set(), self
        while cur and cur.key not in seen:
            seen.add(cur.key)
            out.append(cur)
            cur = registry.get(cur.parent_key) if cur.parent_key else None
        return out

    def tokens(self, registry: ThemeRegistry) -> dict[str, str]:
        merged = dict(DEFAULT_TOKENS)
        for th in reversed(self.chain(registry)):
            vf = th.path / "vars.json"
            if vf.is_file():
                try:
                    for k, v in json.loads(vf.read_text(encoding="utf-8")).items():
                        kk = k.replace("-", "_")
                        if kk in merged and isinstance(v, str):
                            merged[kk] = v
                except Exception:
                    pass
        return merged

    def style_css(self, registry: ThemeRegistry) -> str:
        parts: list[str] = []
        for th in reversed(self.chain(registry)):
            f = th.path / "style.css"
            if f.is_file():
                parts.append(f.read_text(encoding="utf-8"))
            css_dir = th.path / "assets" / "css"
            if css_dir.is_dir():
                for cf in sorted(css_dir.glob("*.css")):
                    parts.append(cf.read_text(encoding="utf-8"))
        return "\n".join(parts)

    def scripts_js(self, registry: ThemeRegistry) -> str:
        parts: list[str] = []
        for th in reversed(self.chain(registry)):
            js_dir = th.path / "assets" / "js"
            if js_dir.is_dir():
                for jf in sorted(js_dir.glob("*.js")):
                    parts.append(jf.read_text(encoding="utf-8"))
        return "\n".join(parts)

    def find_asset(self, registry: ThemeRegistry, rel: str) -> tuple[str | None, Path | None]:
        clean = (rel or "").lstrip("/")
        if not clean or ".." in clean.split("/"):
            return None, None
        for th in self.chain(registry):
            base = (th.path / "assets").resolve()
            target = (base / clean).resolve()
            if str(target).startswith(str(base) + os.sep) and target.is_file():
                return th.key, target
        return None, None

    def template_dirs(self, registry: ThemeRegistry) -> list[str]:
        return [str(th.path / "templates") for th in self.chain(registry) if (th.path / "templates").is_dir()]

    def settings_schema(self) -> dict[str, dict]:
        raw = self.meta.get("settings") or {}
        if not isinstance(raw, dict):
            return {}
        return {k: v for k, v in raw.items() if isinstance(v, dict) and v.get("type")}

    def home_sections_schema(self) -> list[dict]:
        raw = self.meta.get("home_sections") or []
        return [s for s in raw if isinstance(s, dict) and s.get("type") and s.get("label")]


class ThemeRegistry:
    """Manages one or more theme search directories (supports Open-Core + Pro themes dir)."""

    def __init__(self, theme_dirs: list[Path], custom_dir: Path, signing_secret: str) -> None:
        self.theme_dirs = [d for d in theme_dirs if d]
        self.custom_dir = custom_dir
        self._secret = signing_secret
        self._pkgs: dict[str, ThemePackage] = {}
        self._envs: dict[str, SandboxedEnvironment] = {}
        self._locales: dict[tuple[str, str], dict[str, str]] = {}
        self.reload()

    def reload(self) -> None:
        self._pkgs.clear()
        self._envs.clear()
        self._locales.clear()
        for base in self.theme_dirs:
            if not base.is_dir():
                continue
            for d in sorted(base.iterdir()):
                if d.is_dir() and d.name != "custom":
                    self._register_dir(d, custom=False)
        if self.custom_dir.is_dir():
            for d in sorted(self.custom_dir.iterdir()):
                if d.is_dir():
                    self._register_dir(d, custom=True)

    def _register_dir(self, path: Path, *, custom: bool) -> None:
        mf = path / "theme.json"
        if not mf.is_file():
            return
        try:
            meta = json.loads(mf.read_text(encoding="utf-8"))
        except Exception:
            return
        key = str(meta.get("key") or path.name).strip().lower()
        self._pkgs[key] = ThemePackage(key, path, meta, custom=custom)

    def list_all(self) -> list[ThemePackage]:
        return list(self._pkgs.values())

    def get(self, key: str | None) -> ThemePackage | None:
        if not key:
            return None
        return self._pkgs.get(key)

    def resolve_active(self, key: str | None) -> ThemePackage:
        pkg = self.get(key) or self.get(DEFAULT_THEME_KEY)
        if not pkg and self._pkgs:
            pkg = next(iter(self._pkgs.values()))
        if not pkg:
            raise RuntimeError("No theme packages installed")
        return pkg

    def env_for(self, pkg: ThemePackage) -> SandboxedEnvironment:
        if pkg.key not in self._envs:
            dirs = pkg.template_dirs(self)
            if not dirs:
                raise RuntimeError(f"Theme {pkg.key!r} has no templates directory")
            self._envs[pkg.key] = SandboxedEnvironment(
                loader=FileSystemLoader(dirs),
                autoescape=True,
                trim_blocks=True,
                lstrip_blocks=True,
            )
        return self._envs[pkg.key]

    def load_locale(self, pkg: ThemePackage, lang: str) -> dict[str, str]:
        cache_key = (pkg.key, lang)
        if cache_key in self._locales:
            return self._locales[cache_key]
        merged: dict[str, str] = {}
        parts = (lang or "").split("-")
        cands = [lang] + ([f"{parts[0]}-{parts[1].upper()}", parts[0]] if len(parts) > 1 else [])
        for th in reversed(pkg.chain(self)):
            for cand in reversed(cands):
                for fname in ([f"{cand}.default.json", f"{cand}.json"] if lang.startswith("zh") else [f"{cand}.json"]):
                    f = th.path / "locales" / fname
                    if f.is_file():
                        try:
                            merged.update(json.loads(f.read_text(encoding="utf-8")))
                        except Exception:
                            pass
        self._locales[cache_key] = merged
        return merged

    def preview_signature(self, key: str) -> str:
        return hmac.new(self._secret.encode("utf-8"), f"theme-preview:{key}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    def verify_preview_signature(self, key: str, sig: str) -> bool:
        return bool(key and sig and self.get(key) and hmac.compare_digest(sig, self.preview_signature(key)))

    def install_zip(self, raw: bytes) -> tuple[bool, str]:
        if len(raw) > 4 * 1024 * 1024:
            return False, "Theme zip exceeds 4MB limit"
        try:
            zf = zipfile.ZipFile(io.BytesIO(raw))
        except Exception:
            return False, "Invalid zip archive"
        names = [n for n in zf.namelist() if not n.endswith("/")]
        if not names or len(names) > 120:
            return False, "Empty or too many files in zip"
        roots = {n.split("/")[0] for n in names}
        prefix = (names[0].split("/")[0] + "/") if (all("/" in n for n in names) and len(roots) == 1) else ""
        inner = [n[len(prefix) :] for n in names if n[len(prefix) :]]
        if "theme.json" not in inner:
            return False, "Missing theme.json"
        for n in inner:
            if Path(n).suffix.lower() not in ALLOWED_ZIP_SUFFIXES or ".." in n.split("/"):
                return False, f"Disallowed file in theme zip: {n}"
        meta = json.loads(zf.read(prefix + "theme.json").decode("utf-8"))
        key = (meta.get("key") or "").strip().lower()
        if not THEME_KEY_RE.match(key):
            return False, "Invalid theme key in theme.json"
        target = (self.custom_dir / key).resolve()
        target.mkdir(parents=True, exist_ok=True)
        for n in inner:
            dest = (target / n).resolve()
            if not dest.is_relative_to(target):
                return False, "Path traversal detected in zip"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(prefix + n))
        self.reload()
        return True, f"Theme '{key}' installed"

    def delete_custom(self, key: str) -> bool:
        pkg = self.get(key)
        if not pkg or not pkg.custom:
            return False
        shutil.rmtree(pkg.path, ignore_errors=True)
        self.reload()
        return True

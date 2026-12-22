"""End-to-end API, RBAC, SSR theme rendering, CSRF, media, and Plugin SDK tests."""

from __future__ import annotations

import io
import re

from PIL import Image


def _make_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(99, 102, 241)).save(buf, format="PNG")
    return buf.getvalue()


def test_full_cms_api_rbac_ssr_and_plugins_flow(app_client):
    # 1. Health + OpenAPI
    assert app_client.get("/healthz").json()["status"] == "ok"
    assert app_client.get("/api/openapi.json").status_code == 200

    # 2. Owner login via REST API
    res = app_client.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPassword123!"})
    assert res.status_code == 200
    assert res.json()["role"] == "owner"

    # 3. Create published entry + verify pre-rendered HTML & TOC
    created = app_client.post(
        "/api/v1/admin/entries",
        json={
            "title": "Welcome to DawnCMS v2",
            "slug": "welcome-v2",
            "description": "Next-gen modular Python CMS",
            "content_md": "## Architecture\n\nFastAPI + SQLAlchemy 2.0 + **Sandboxed Themes**.",
            "status": "published",
            "visibility": "public",
        },
    )
    assert created.status_code == 201
    entry = created.json()
    assert entry["slug"] == "welcome-v2"
    assert "Architecture" in entry["content_html"]
    assert len(entry["toc"]) == 1

    # 4. Headless Public API returns paginated entries (without leaking content_md)
    pub_list = app_client.get("/api/v1/public/entries")
    assert pub_list.status_code == 200
    assert pub_list.json()["total"] == 1
    assert "content_md" not in pub_list.json()["items"][0]

    # 5. Front-end SSR renders cleanly with the real `shimo` theme
    home = app_client.get("/")
    assert home.status_code == 200
    assert "Welcome to DawnCMS v2" in home.text

    detail = app_client.get("/uncategorized/welcome-v2")
    assert detail.status_code == 200
    assert "FastAPI + SQLAlchemy 2.0" in detail.text

    # 6. Slug rename automatically creates 301 redirect in same transaction
    upd = app_client.patch(f"/api/v1/admin/entries/{entry['id']}", json={"slug": "welcome-v2-renamed"})
    assert upd.status_code == 200
    redir = app_client.get("/uncategorized/welcome-v2", follow_redirects=False)
    assert redir.status_code == 301
    assert redir.headers["location"] == "/uncategorized/welcome-v2-renamed"

    # 7. Feeds (sitemap.xml, robots.txt, feed.xml)
    assert "welcome-v2-renamed" in app_client.get("/sitemap.xml").text
    assert "Sitemap:" in app_client.get("/robots.txt").text
    assert "Welcome to DawnCMS v2" in app_client.get("/feed.xml").text

    # 8. Media upload converts PNG -> WebP and rejects SVG XSS
    up_ok = app_client.post("/api/v1/admin/media/upload", files={"file": ("demo.png", _make_png_bytes(), "image/png")})
    assert up_ok.status_code == 201
    assert up_ok.json()["file_url"].endswith(".webp")
    assert app_client.get(up_ok.json()["file_url"]).status_code == 200

    up_svg = app_client.post(
        "/api/v1/admin/media/upload",
        files={"file": ("evil.svg", b"<svg onload='alert(1)'></svg>", "image/svg+xml")},
    )
    assert up_svg.status_code == 400

    # 9. Plugin SDK Schema-Driven UI settings + head_extra hook
    plugins = app_client.get("/api/v1/admin/plugins").json()
    plugin_ids = {p["id"] for p in plugins}
    assert {"exporter", "seo_basic"}.issubset(plugin_ids)

    save_p = app_client.put("/api/v1/admin/plugins/seo_basic/settings", json={"values": {"gsc_token": "verify-abc-123"}})
    assert save_p.status_code == 200
    assert 'content="verify-abc-123"' in app_client.get("/").text

    # 10. RBAC: create an `author` user + API Key check (author cannot publish!)
    author_res = app_client.post(
        "/api/v1/admin/users",
        json={"username": "writer1", "password": "WriterPassword123!", "role": "author"},
    )
    assert author_res.status_code == 201

    key_res = app_client.post("/api/v1/admin/api-keys", json={"name": "CI Key", "scopes": "entry:read"})
    assert key_res.status_code == 201
    api_secret = key_res.json()["secret"]

    app_client.post("/api/v1/auth/logout")
    # Scoped Bearer API Key can read admin entries, cannot write
    assert app_client.get("/api/v1/admin/entries", headers={"Authorization": f"Bearer {api_secret}"}).status_code == 200
    assert (
        app_client.post(
            "/api/v1/admin/entries",
            headers={"Authorization": f"Bearer {api_secret}"},
            json={"title": "Blocked", "content_md": "x"},
        ).status_code
        == 403
    )

    # Author login cannot publish directly
    assert app_client.post("/api/v1/auth/login", json={"username": "writer1", "password": "WriterPassword123!"}).status_code == 200
    pub_attempt = app_client.post("/api/v1/admin/entries", json={"title": "Draft only", "status": "published"})
    assert pub_attempt.status_code == 403
    draft_ok = app_client.post("/api/v1/admin/entries", json={"title": "Author Draft", "status": "draft"})
    assert draft_ok.status_code == 201


def test_htmx_admin_csrf_protection(app_client):
    login_html = app_client.get("/dadmin/login").text
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', login_html)
    assert m is not None
    csrf = m.group(1)

    # Missing CSRF -> 403
    bad = app_client.post("/dadmin/login", data={"username": "admin", "password": "AdminPassword123!"})
    assert bad.status_code == 403

    # Valid CSRF -> 303 to /dadmin
    good = app_client.post(
        "/dadmin/login",
        data={"username": "admin", "password": "AdminPassword123!", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert good.status_code == 303
    assert good.headers["location"] == "/dadmin"

    dash = app_client.get("/dadmin")
    assert dash.status_code == 200
    assert "Community HTMX Admin" in dash.text

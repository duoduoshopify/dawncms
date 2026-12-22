"""End-to-end tests for all 7 migrated themes and the visual theme editor (draft/preview/publish/discard/reset)."""

from __future__ import annotations

ALL_THEMES = ["baiye", "classic", "mori", "noir", "owenboker", "shimo", "sudo"]


def _login(app_client) -> None:
    res = app_client.post("/api/v1/auth/login", json={"username": "admin", "password": "AdminPassword123!"})
    assert res.status_code == 200


def test_all_seven_themes_render_home_and_post(app_client):
    _login(app_client)

    # Seed two published articles so featured, recent, prev/next, related, docs_groups are all exercised
    for idx, title in enumerate(["第一篇测试文章", "第二篇深度指南"], start=1):
        r = app_client.post(
            "/api/v1/admin/entries",
            json={
                "title": title,
                "slug": f"theme-smoke-{idx}",
                "description": f"Summary for {title}",
                "content_md": f"## 第 {idx} 节\n\n正文内容包含**加粗**与`代码`。",
                "status": "published",
            },
        )
        assert r.status_code == 201

    themes_res = app_client.get("/api/v1/admin/themes")
    assert themes_res.status_code == 200
    keys = {t["key"] for t in themes_res.json()}
    for expected in ALL_THEMES:
        assert expected in keys, f"Missing theme {expected}"

    for key in ALL_THEMES:
        act = app_client.post("/api/v1/admin/themes/activate", json={"theme_key": key})
        assert act.status_code == 200

        home = app_client.get("/")
        assert home.status_code == 200, f"Theme {key} failed to render /"
        assert "第二篇深度指南" in home.text

        detail = app_client.get("/uncategorized/theme-smoke-2")
        assert detail.status_code == 200, f"Theme {key} failed to render post detail"
        assert "第二篇深度指南" in detail.text
        assert "正文内容包含" in detail.text


def test_visual_theme_editor_draft_preview_publish_discard_reset(app_client):
    _login(app_client)

    # Create a published entry so owenboker home_sections renders
    app_client.post(
        "/api/v1/admin/entries",
        json={
            "title": "视觉编辑器测试文章",
            "slug": "editor-preview-post",
            "description": "Preview description",
            "content_md": "## 标题\n\nHello visual editor",
            "status": "published",
        },
    )

    # Activate owenboker
    app_client.post("/api/v1/admin/themes/activate", json={"theme_key": "owenboker"})

    # 1. Inspect initial editor state
    ed = app_client.get("/api/v1/admin/themes/owenboker/editor")
    assert ed.status_code == 200
    state = ed.json()
    assert state["theme"]["key"] == "owenboker"
    assert state["has_draft"] is False
    assert len(state["sections"]) >= 5
    preview_url = state["preview_url"]
    assert "__theme_preview=owenboker" in preview_url
    assert "__sig=" in preview_url

    # 2. Save draft (custom accent color + switch layout to Magazine + hide 'topics' section)
    draft_sections = [
        {"type": s["type"], "enabled": (s["type"] != "topics"), "settings": s["settings"]}
        for s in reversed(state["sections"])
    ]
    draft_res = app_client.post(
        "/api/v1/admin/themes/owenboker/draft",
        json={
            "settings": {
                "accent_color": "#ff3366",
                "body_font": "Inter",
                "home_layout": "Magazine",
                "about_card_text": "这是草稿阶段的站点介绍",
            },
            "sections": draft_sections,
        },
    )
    assert draft_res.status_code == 200
    draft_body = draft_res.json()
    assert draft_body["has_draft"] is True
    assert "--accent:#ff3366" in draft_body["css"]
    assert "fonts.googleapis.com" in draft_body["imports"]

    # 3. Live site MUST NOT show draft changes yet, nor inject postMessage bridge
    live_html = app_client.get("/").text
    assert "--accent:#ff3366" not in live_html
    assert "dawn-theme-preview" not in live_html

    # 4. Invalid signature MUST NOT leak draft
    bad_preview = app_client.get("/?__theme_preview=owenboker&__sig=deadbeef").text
    assert "--accent:#ff3366" not in bad_preview
    assert "dawn-theme-preview" not in bad_preview

    # 5. Valid HMAC-signed preview MUST show draft CSS + postMessage bridge + Magazine layout
    signed_preview = app_client.get(preview_url)
    assert signed_preview.status_code == 200
    assert "--accent:#ff3366" in signed_preview.text
    assert "dawn-theme-preview" in signed_preview.text
    assert "window.location.origin" in signed_preview.text

    # 6. Preview CSS endpoint returns instant CSS rules
    pcss = app_client.post(
        "/api/v1/admin/themes/owenboker/preview-css",
        json={"settings": {"accent_color": "#00aa88", "headings_font": "Playfair Display"}},
    )
    assert pcss.status_code == 200
    assert "--accent:#00aa88" in pcss.json()["css"]
    assert "Playfair+Display" in pcss.json()["imports"]

    # 7. Publish draft -> live site now reflects draft color, and has_draft clears
    pub = app_client.post("/api/v1/admin/themes/owenboker/publish")
    assert pub.status_code == 200
    assert pub.json()["published_count"] >= 2

    live_after = app_client.get("/").text
    assert "--accent:#ff3366" in live_after

    ed_after = app_client.get("/api/v1/admin/themes/owenboker/editor").json()
    assert ed_after["has_draft"] is False
    assert ed_after["settings"]["accent_color"] == "#ff3366"

    # 8. Draft & Discard flow
    app_client.post(
        "/api/v1/admin/themes/owenboker/draft",
        json={"settings": {"accent_color": "#112233"}},
    )
    assert app_client.get("/api/v1/admin/themes/owenboker/editor").json()["has_draft"] is True

    disc = app_client.post("/api/v1/admin/themes/owenboker/discard")
    assert disc.status_code == 200
    ed_disc = app_client.get("/api/v1/admin/themes/owenboker/editor").json()
    assert ed_disc["has_draft"] is False
    assert ed_disc["settings"]["accent_color"] == "#ff3366"

    # 9. Reset defaults restores theme.json default (#10b315)
    rst = app_client.post("/api/v1/admin/themes/owenboker/reset")
    assert rst.status_code == 200
    ed_rst = app_client.get("/api/v1/admin/themes/owenboker/editor").json()
    assert ed_rst["settings"]["accent_color"] == "#10b315"


def test_htmx_visual_theme_editor_page(app_client):
    _login(app_client)

    themes_page = app_client.get("/dadmin/themes")
    assert themes_page.status_code == 200
    assert "/dadmin/themes/owenboker/edit" in themes_page.text
    assert "可视化定制" in themes_page.text

    editor_page = app_client.get("/dadmin/themes/owenboker/edit")
    assert editor_page.status_code == 200
    assert "theme-preview-frame" in editor_page.text
    assert "首页区块编排" in editor_page.text
    assert "dawn-theme-preview" in editor_page.text

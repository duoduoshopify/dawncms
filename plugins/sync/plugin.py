# ============================================================
# DawnCMS — 独立博客内容管理系统
# Copyright (c) 2026 DawnCMS. All rights reserved.
# ============================================================
# plugins/sync/plugin.py
# 发布同步插件：把文章一键推送到站外平台，全部后台配置：
#   1. 微信公众号：AppID/AppSecret → 封面与正文图片转存微信素材 → 写入草稿箱
#      （在公众号后台最终确认发布，符合平台规范）
#   2. 站点 API（WordPress 兼容）：站点地址 + 用户名 + 应用密码 → REST API 建草稿/发布
#   3. 自定义 Webhook：POST JSON 到任意地址（企业微信/自建接口/IFTTT 等）
# 每次推送记录到同步日志；未启用或配置不全的渠道在文章编辑页自动隐藏。

import io
import re
import time
from pathlib import Path
from urllib.parse import quote

import aiohttp
import aiosqlite
from fasthtml.common import *

from blog.dawn_factory import dawn_get_blog_db
from dawn_config import DAWN_SITE_BASE_URL
from services.dawn_blog_service import DawnBlogService
from services.dawn_markdown_renderer import DawnMarkdownRenderer
from routes.admin.dawn_shell import (
    _dawn_admin_shell, _dawn_require_admin, _dawn_msg,
    DAWN_INPUT, DAWN_LABEL, DAWN_BTN, DAWN_BTN_GHOST, dawn_register_admin_page,
)
from plugins import dawn_register_hook

DAWN_PLUGIN = {
    "key": "sync",
    "label": "发布同步",
    "group": "插件",
    "icon": "📡",
    "url": "/dadmin/plugins/sync",
    "api_version": 1,
}

DAWN_CHANNELS = {
    "wechat": "微信公众号",
    "wordpress": "站点 API",
    "webhook": "自定义 Webhook",
}

_DAWN_TABLES_READY = False
_DAWN_WX_TOKEN = {"token": "", "exp": 0}

# 微信图片接口接受的格式；其余格式（webp/avif 等）统一转 JPEG
_DAWN_WX_IMAGE_FMTS = {"JPEG", "PNG", "GIF", "BMP"}
_DAWN_WX_MAX_IMAGES = 20


# ---------- 存储 ----------

async def _dawn_ensure_tables():
    global _DAWN_TABLES_READY
    if _DAWN_TABLES_READY:
        return
    db = await dawn_get_blog_db()
    await db.execute("CREATE TABLE IF NOT EXISTS plugin_sync_config ("
                     "key TEXT PRIMARY KEY, value TEXT DEFAULT '')")
    await db.execute("""CREATE TABLE IF NOT EXISTS plugin_sync_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_id INTEGER DEFAULT 0,
        channel TEXT DEFAULT '',
        status TEXT DEFAULT '',
        detail TEXT DEFAULT '',
        url TEXT DEFAULT '',
        created_at TEXT DEFAULT CURRENT_TIMESTAMP)""")
    await db.commit()
    await db.close()
    _DAWN_TABLES_READY = True


async def _dawn_get_config() -> dict:
    await _dawn_ensure_tables()
    db = await dawn_get_blog_db()
    db.row_factory = aiosqlite.Row
    rows = await (await db.execute("SELECT key, value FROM plugin_sync_config")).fetchall()
    await db.close()
    return {r["key"]: r["value"] for r in rows}


async def _dawn_save_config(channel: str, data: dict):
    fields = {
        "wechat": ("wechat_appid", "wechat_secret", "wechat_enabled"),
        "wordpress": ("wp_url", "wp_user", "wp_password", "wp_status", "wp_enabled"),
        "webhook": ("hook_url", "hook_token", "hook_enabled"),
    }.get(channel, ())
    await _dawn_ensure_tables()
    db = await dawn_get_blog_db()
    for k in fields:
        v = data.get(k, "0" if k.endswith("_enabled") else "")
        await db.execute(
            "INSERT INTO plugin_sync_config(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
    await db.commit()
    await db.close()


async def _dawn_log(post_id: int, channel: str, status: str, detail: str = "", url: str = ""):
    await _dawn_ensure_tables()
    db = await dawn_get_blog_db()
    await db.execute(
        "INSERT INTO plugin_sync_log(post_id, channel, status, detail, url) VALUES(?,?,?,?,?)",
        (post_id, channel, status, detail[:500], url[:300]))
    await db.commit()
    await db.close()


async def _dawn_recent_logs(limit: int = 30) -> list:
    await _dawn_ensure_tables()
    db = await dawn_get_blog_db()
    db.row_factory = aiosqlite.Row
    rows = await (await db.execute(
        "SELECT * FROM plugin_sync_log ORDER BY id DESC LIMIT ?", (limit,))).fetchall()
    await db.close()
    return [dict(r) for r in rows]


def _dawn_channel_enabled(cfg: dict, channel: str) -> bool:
    if channel == "wechat":
        return cfg.get("wechat_enabled") == "1" and bool(cfg.get("wechat_appid") and cfg.get("wechat_secret"))
    if channel == "wordpress":
        return cfg.get("wp_enabled") == "1" and \
            bool(cfg.get("wp_url") and cfg.get("wp_user") and cfg.get("wp_password"))
    if channel == "webhook":
        return cfg.get("hook_enabled") == "1" and bool(cfg.get("hook_url"))
    return False


# ---------- 工具 ----------

def _dawn_plain_text(md: str, limit: int = 120) -> str:
    t = re.sub(r"```.*?```", " ", md or "", flags=re.S)
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", t)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"[#>*`\-]", " ", t)
    return re.sub(r"\s+", " ", t).strip()[:limit]


def _dawn_post_url(post: dict) -> str:
    return f"{DAWN_SITE_BASE_URL}/{post.get('slug', '')}"


async def _dawn_load_image(ref: str) -> tuple[bytes, str]:
    """把图片引用（本地 /static 路径或 http(s) URL）读成字节。失败抛 RuntimeError。"""
    ref = (ref or "").strip()
    if not ref:
        raise RuntimeError("图片地址为空")
    if ref.startswith("/"):
        path = (Path(".") / ref.lstrip("/")).resolve()
        if not path.is_file():
            raise RuntimeError(f"本地图片不存在：{ref}")
        return path.read_bytes(), path.name
    if ref.startswith("http://") or ref.startswith("https://"):
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as sess:
            async with sess.get(ref) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"下载图片失败（HTTP {resp.status}）：{ref[:80]}")
                return await resp.read(), ref.rsplit("/", 1)[-1][:60] or "image"
    raise RuntimeError(f"不支持的图片地址：{ref[:80]}")


def _dawn_wechat_image(raw: bytes, name: str) -> tuple[bytes, str]:
    """转成微信接受的图片格式（jpg/png/gif/bmp）；gif 保持原样以保留动图。"""
    from PIL import Image
    img = Image.open(io.BytesIO(raw))
    if (img.format or "").upper() in _DAWN_WX_IMAGE_FMTS:
        ext = "jpg" if img.format.upper() == "JPEG" else img.format.lower()
        return raw, re.sub(r"\.\w+$", f".{ext}", name)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue(), re.sub(r"\.\w+$", ".jpg", name)


# ---------- 微信公众号 ----------

_DAWN_WX_ERR = {
    40001: "AppSecret 错误或 access_token 无效",
    40013: "AppID 不正确",
    40125: "AppSecret 不正确",
    40164: "服务器 IP 不在公众号白名单：请到公众号后台「设置与开发 → 基本配置 → IP白名单」加入本服务器出口 IP",
    45009: "接口调用达到今日上限",
    41001: "access_token 缺失",
}


async def _dawn_wx_api(method: str, url: str, **kwargs) -> dict:
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as sess:
        async with getattr(sess, method)(url, **kwargs) as resp:
            data = await resp.json(content_type=None)
    code = data.get("errcode", 0)
    if code:
        raise RuntimeError(_DAWN_WX_ERR.get(code, f"微信接口错误 {code}：{data.get('errmsg', '')}"))
    return data


async def _dawn_wx_token(cfg: dict, refresh: bool = False) -> str:
    now = time.time()
    if not refresh and _DAWN_WX_TOKEN["token"] and now < _DAWN_WX_TOKEN["exp"]:
        return _DAWN_WX_TOKEN["token"]
    data = await _dawn_wx_api(
        "get",
        "https://api.weixin.qq.com/cgi-bin/token?grant_type=client_credential"
        f"&appid={cfg.get('wechat_appid', '')}&secret={cfg.get('wechat_secret', '')}")
    token = data.get("access_token", "")
    if not token:
        raise RuntimeError("未获取到 access_token")
    _DAWN_WX_TOKEN["token"] = token
    _DAWN_WX_TOKEN["exp"] = now + int(data.get("expires_in", 7200)) - 300
    return token


async def _dawn_wx_upload(token: str, path: str, ref: str, extra: str = "") -> dict:
    raw, name = await _dawn_load_image(ref)
    payload, filename = _dawn_wechat_image(raw, name)
    form = aiohttp.FormData()
    form.add_field("media", payload, filename=filename,
                   content_type="image/jpeg" if filename.endswith(".jpg") else "image/png")
    return await _dawn_wx_api(
        "post", f"https://api.weixin.qq.com/cgi-bin/{path}?access_token={token}{extra}", data=form)


async def _dawn_wx_prepare_html(token: str, html: str) -> str:
    """把正文 <img> 转存到微信图床并替换 src，最多处理前 N 张；失败的保留原地址。"""
    srcs = re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', html or "")
    for src in list(dict.fromkeys(srcs))[:_DAWN_WX_MAX_IMAGES]:
        try:
            data = await _dawn_wx_upload(token, "media/uploadimg", src)
            if data.get("url"):
                html = html.replace(src, data["url"])
        except Exception:
            pass
    return html


async def _dawn_wechat_push(post: dict, cfg: dict) -> str:
    cover = (post.get("cover_image") or "").strip()
    if not cover:
        m = re.search(r"!\[[^\]]*\]\(([^)\s]+)[^)]*\)", post.get("content") or "")
        cover = m.group(1) if m else ""
    if not cover:
        raise RuntimeError("微信公众号要求封面图：请先为文章设置封面图（或在正文中插入图片）")
    token = await _dawn_wx_token(cfg)
    thumb = await _dawn_wx_upload(token, "material/add_material", cover, extra="&type=image")
    media_id = thumb.get("media_id", "")
    if not media_id:
        raise RuntimeError("封面上传微信素材库失败")
    html = await _dawn_wx_prepare_html(token, DawnMarkdownRenderer.dawn_render(post.get("content") or ""))
    digest = (post.get("description") or "").strip() or _dawn_plain_text(post.get("content") or "")
    body = {"articles": [{
        "title": post.get("title", "")[:64],
        "author": (post.get("author") or "")[:8],
        "digest": digest[:120],
        "content": html,
        "content_source_url": _dawn_post_url(post),
        "thumb_media_id": media_id,
        "need_open_comment": 0,
        "only_fans_can_comment": 0,
    }]}
    data = await _dawn_wx_api(
        "post", f"https://api.weixin.qq.com/cgi-bin/draft/add?access_token={token}",
        json=body)
    return f"已写入公众号草稿箱（media_id: {data.get('media_id', '')}），请到公众号后台确认发布"


# ---------- 站点 API（WordPress 兼容） ----------

def _dawn_wp_auth(cfg: dict) -> aiohttp.BasicAuth:
    return aiohttp.BasicAuth(cfg.get("wp_user", ""), cfg.get("wp_password", ""))


async def _dawn_wp_push(post: dict, cfg: dict) -> tuple[str, str]:
    base = cfg.get("wp_url", "").rstrip("/")
    html = DawnMarkdownRenderer.dawn_render(post.get("content") or "")
    body = {
        "title": post.get("title", ""),
        "content": html,
        "excerpt": (post.get("description") or "").strip() or _dawn_plain_text(post.get("content") or ""),
        "status": cfg.get("wp_status") or "draft",
    }
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as sess:
        async with sess.post(f"{base}/wp-json/wp/v2/posts", json=body,
                             auth=_dawn_wp_auth(cfg)) as resp:
            if resp.status not in (200, 201):
                detail = (await resp.text())[:200]
                hint = "（检查站点地址、用户名和应用密码；应用密码在对方站点后台生成）" \
                    if resp.status in (401, 403) else ""
                raise RuntimeError(f"站点 API 返回 HTTP {resp.status}{hint}：{detail}")
            data = await resp.json()
    return data.get("link", ""), "draft" if body["status"] == "draft" else "published"


# ---------- 自定义 Webhook ----------

async def _dawn_hook_push(post: dict, cfg: dict, event: str = "post.sync") -> str:
    url = cfg.get("hook_url", "").strip()
    headers = {"Content-Type": "application/json"}
    if cfg.get("hook_token"):
        headers["Authorization"] = f"Bearer {cfg['hook_token']}"
    payload = {
        "event": event,
        "title": post.get("title", ""),
        "slug": post.get("slug", ""),
        "url": _dawn_post_url(post),
        "author": post.get("author", ""),
        "description": post.get("description") or "",
        "html": DawnMarkdownRenderer.dawn_render(post.get("content") or "") if event == "post.sync" else "",
        "markdown": post.get("content") or "" if event == "post.sync" else "",
    }
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as sess:
        async with sess.post(url, json=payload, headers=headers) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"Webhook 返回 HTTP {resp.status}：{(await resp.text())[:150]}")
    return url


# ---------- 推送调度 ----------

async def _dawn_push(channel: str, post: dict, cfg: dict) -> str:
    """返回成功说明文字。失败抛 RuntimeError。"""
    if channel == "wechat":
        return await _dawn_wechat_push(post, cfg)
    if channel == "wordpress":
        link, status = await _dawn_wp_push(post, cfg)
        note = "草稿" if status == "draft" else "已发布"
        return f"已通过站点 API 创建{note}" + (f"：{link}" if link else "")
    if channel == "webhook":
        return f"Webhook 已送达：{await _dawn_hook_push(post, cfg)}"
    raise RuntimeError("未知渠道")


async def _dawn_test(channel: str, cfg: dict) -> str:
    if channel == "wechat":
        await _dawn_wx_token(cfg, refresh=True)
        return "access_token 获取成功（AppID/AppSecret 与 IP 白名单均有效）"
    if channel == "wordpress":
        base = cfg.get("wp_url", "").rstrip("/")
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as sess:
            async with sess.get(f"{base}/wp-json/wp/v2/users/me", auth=_dawn_wp_auth(cfg)) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}：{(await resp.text())[:150]}")
                data = await resp.json()
        return f"连接成功，登录身份：{data.get('name') or data.get('slug')}"
    if channel == "webhook":
        await _dawn_hook_push({}, cfg, event="ping")
        return "ping 已送达，对端接受"
    raise RuntimeError("未知渠道")


# ---------- 后台页面 ----------

def _dawn_check(name: str, checked: bool):
    return Input(type="checkbox", name=name, value="1", checked=checked,
                 cls="w-4 h-4 accent-indigo-500 mr-2 align-middle")


def _dawn_wechat_card(cfg: dict):
    return Div(
        H3("微信公众号", cls="text-white font-bold text-sm mb-1"),
        P("推送到公众号「草稿箱」，你在公众号后台确认后发布。需要公众号 AppID / AppSecret"
          "（设置与开发 → 基本配置），并把本服务器出口 IP 加入 IP 白名单。"
          "文章需有封面图；正文图片会自动转存微信图床（webp 等格式自动转 JPEG）。",
          cls="text-slate-500 text-xs mb-3"),
        Form(
            Div(Label("AppID", cls=DAWN_LABEL),
                Input(name="wechat_appid", value=cfg.get("wechat_appid", ""), cls=DAWN_INPUT),
                cls="mb-3"),
            Div(Label("AppSecret", cls=DAWN_LABEL),
                Input(name="wechat_secret", value=cfg.get("wechat_secret", ""), type="password", cls=DAWN_INPUT),
                cls="mb-3"),
            Div(_dawn_check("wechat_enabled", cfg.get("wechat_enabled") == "1"),
                Span("启用该渠道", cls="text-slate-400 text-xs"), cls="mb-3"),
            Div(
                Button("保存配置", type="submit", cls=DAWN_BTN),
                Button("测试连接", type="button", cls=DAWN_BTN_GHOST + " ml-2",
                       hx_post="/dadmin/plugins/sync/test", hx_vals='{"channel":"wechat"}',
                       hx_target="#sync-test-wechat", hx_swap="innerHTML"),
                Span(id="sync-test-wechat", cls="text-xs ml-3 text-slate-400"),
                cls="flex items-center"
            ),
            method="post", action="/dadmin/plugins/sync/config/wechat"),
        cls="p-5 rounded-2xl border border-slate-800 bg-slate-900/40 mb-5"
    )


def _dawn_wordpress_card(cfg: dict):
    status = cfg.get("wp_status") or "draft"
    return Div(
        H3("站点 API（REST）", cls="text-white font-bold text-sm mb-1"),
        P("适用于任何兼容标准 REST API 的站点程序（如 WordPress 5.6+、Typecho 等）。"
          "在对方站点后台生成应用密码（WP：用户 → 个人资料 → 应用密码），不要使用登录密码。",
          cls="text-slate-500 text-xs mb-3"),
        Form(
            Div(Label("站点地址（如 https://example.com）", cls=DAWN_LABEL),
                Input(name="wp_url", value=cfg.get("wp_url", ""), cls=DAWN_INPUT), cls="mb-3"),
            Div(Label("用户名", cls=DAWN_LABEL),
                Input(name="wp_user", value=cfg.get("wp_user", ""), cls=DAWN_INPUT), cls="mb-3"),
            Div(Label("应用密码", cls=DAWN_LABEL),
                Input(name="wp_password", value=cfg.get("wp_password", ""), type="password", cls=DAWN_INPUT),
                cls="mb-3"),
            Div(Label("推送状态", cls=DAWN_LABEL),
                Select(
                    Option("存为草稿（推荐）", value="draft", selected=status == "draft"),
                    Option("直接发布", value="publish", selected=status == "publish"),
                    name="wp_status", cls=DAWN_INPUT), cls="mb-3"),
            Div(_dawn_check("wp_enabled", cfg.get("wp_enabled") == "1"),
                Span("启用该渠道", cls="text-slate-400 text-xs"), cls="mb-3"),
            Div(
                Button("保存配置", type="submit", cls=DAWN_BTN),
                Button("测试连接", type="button", cls=DAWN_BTN_GHOST + " ml-2",
                       hx_post="/dadmin/plugins/sync/test", hx_vals='{"channel":"wordpress"}',
                       hx_target="#sync-test-wordpress", hx_swap="innerHTML"),
                Span(id="sync-test-wordpress", cls="text-xs ml-3 text-slate-400"),
                cls="flex items-center"
            ),
            method="post", action="/dadmin/plugins/sync/config/wordpress"),
        cls="p-5 rounded-2xl border border-slate-800 bg-slate-900/40 mb-5"
    )


def _dawn_webhook_card(cfg: dict):
    return Div(
        H3("自定义 Webhook", cls="text-white font-bold text-sm mb-1"),
        P("推送时以 POST JSON 发送文章标题、链接、摘要、HTML 与 Markdown 原文到指定地址，"
          "可对接企业微信机器人、自建发布接口、IFTTT / n8n 自动化等任何平台。",
          cls="text-slate-500 text-xs mb-3"),
        Form(
            Div(Label("Webhook 地址", cls=DAWN_LABEL),
                Input(name="hook_url", value=cfg.get("hook_url", ""), cls=DAWN_INPUT), cls="mb-3"),
            Div(Label("Bearer Token（可选，用于对方鉴权）", cls=DAWN_LABEL),
                Input(name="hook_token", value=cfg.get("hook_token", ""), type="password", cls=DAWN_INPUT),
                cls="mb-3"),
            Div(_dawn_check("hook_enabled", cfg.get("hook_enabled") == "1"),
                Span("启用该渠道", cls="text-slate-400 text-xs"), cls="mb-3"),
            Div(
                Button("保存配置", type="submit", cls=DAWN_BTN),
                Button("测试连接", type="button", cls=DAWN_BTN_GHOST + " ml-2",
                       hx_post="/dadmin/plugins/sync/test", hx_vals='{"channel":"webhook"}',
                       hx_target="#sync-test-webhook", hx_swap="innerHTML"),
                Span(id="sync-test-webhook", cls="text-xs ml-3 text-slate-400"),
                cls="flex items-center"
            ),
            method="post", action="/dadmin/plugins/sync/config/webhook"),
        cls="p-5 rounded-2xl border border-slate-800 bg-slate-900/40 mb-5"
    )


def _dawn_log_card(logs: list):
    if not logs:
        body = P("暂无同步记录。", cls="text-slate-600 text-xs")
    else:
        rows = []
        for log in logs:
            ok = log["status"] == "ok"
            rows.append(Tr(
                Td(log["created_at"], cls="px-3 py-2 text-slate-500 text-xs whitespace-nowrap"),
                Td(f"#{log['post_id']}", cls="px-3 py-2 text-slate-500 text-xs"),
                Td(DAWN_CHANNELS.get(log["channel"], log["channel"]),
                   cls="px-3 py-2 text-slate-300 text-xs whitespace-nowrap"),
                Td(Span("成功" if ok else "失败",
                        cls="text-emerald-400" if ok else "text-red-400"),
                   cls="px-3 py-2 text-xs whitespace-nowrap"),
                Td(log["detail"], cls="px-3 py-2 text-slate-400 text-xs break-all"),
                cls="border-b border-slate-800/60"
            ))
        body = Table(
            Thead(Tr(*[Th(h, cls="px-3 py-2 text-left text-slate-500 text-xs")
                       for h in ("时间", "文章", "渠道", "结果", "详情")])),
            Tbody(*rows),
            cls="w-full rounded-xl overflow-hidden border border-slate-800"
        )
    return Div(H3("同步日志", cls="text-white font-bold text-sm mb-3"), body,
               cls="p-5 rounded-2xl border border-slate-800 bg-slate-900/40")


def dawn_setup(app):
    dawn_register_admin_page(DAWN_PLUGIN["group"], DAWN_PLUGIN["key"], DAWN_PLUGIN["label"],
                             DAWN_PLUGIN["url"], DAWN_PLUGIN["icon"])
    dawn_register_hook("admin_post_panel", _dawn_admin_post_panel)

    @app.get("/dadmin/plugins/sync")
    async def sync_home(session, msg: str = ""):
        if not _dawn_require_admin(session):
            return RedirectResponse("/dadmin/login")
        cfg = await _dawn_get_config()
        logs = await _dawn_recent_logs()
        return _dawn_admin_shell("sync", Div(
            _dawn_msg(msg) if msg else None,
            H1("发布同步", cls="text-2xl font-black text-white mb-2"),
            P("配置渠道后，文章编辑页底部「📡 发布同步」面板可一键推送。"
              "所有推送均为手动触发，成功失败都会记录到下方日志。",
              cls="text-slate-500 text-sm mb-5"),
            _dawn_wechat_card(cfg),
            _dawn_wordpress_card(cfg),
            _dawn_webhook_card(cfg),
            _dawn_log_card(logs),
        ))

    @app.post("/dadmin/plugins/sync/config/{channel}")
    async def sync_save(session, channel: str, request):
        if not _dawn_require_admin(session):
            return RedirectResponse("/dadmin/login")
        if channel not in DAWN_CHANNELS:
            return RedirectResponse("/dadmin/plugins/sync?msg=" + quote("未知渠道"), status_code=303)
        form = await request.form()
        await _dawn_save_config(channel, {k: str(v) for k, v in form.items()})
        return RedirectResponse("/dadmin/plugins/sync?msg=" + quote(f"{DAWN_CHANNELS[channel]}配置已保存"),
                                status_code=303)

    @app.post("/dadmin/plugins/sync/test")
    async def sync_test(session, channel: str = ""):
        if not _dawn_require_admin(session):
            return Span("未登录", cls="text-red-400")
        try:
            cfg = await _dawn_get_config()
            out = await _dawn_test(channel, cfg)
            return Span(f"✅ {out}", cls="text-emerald-400")
        except Exception as e:
            return Span(f"❌ {e}", cls="text-red-400")

    @app.post("/dadmin/plugins/sync/push")
    async def sync_push(session, post_id: int = 0, channel: str = ""):
        if not _dawn_require_admin(session):
            return Span("未登录", cls="text-red-400 text-xs")
        post = await DawnBlogService.get_post_by_id(post_id) if post_id else None
        if not post:
            return Span("文章不存在，请先保存。", cls="text-red-400 text-xs")
        try:
            cfg = await _dawn_get_config()
            detail = await _dawn_push(channel, post, cfg)
            await _dawn_log(post_id, channel, "ok", detail)
            return Span(f"✅ {DAWN_CHANNELS.get(channel, channel)}：{detail}",
                        cls="text-emerald-400 text-xs break-all")
        except Exception as e:
            await _dawn_log(post_id, channel, "fail", str(e))
            return Span(f"❌ {DAWN_CHANNELS.get(channel, channel)}：{e}",
                        cls="text-red-400 text-xs break-all")


# ---------- 文章编辑页底部面板（admin_post_panel 钩子） ----------

async def _dawn_admin_post_panel(post_id: int, post: dict):
    cfg = await _dawn_get_config()
    enabled = [ch for ch in DAWN_CHANNELS if _dawn_channel_enabled(cfg, ch)]
    if not enabled:
        return Div(
            Span("📡 发布同步", cls="text-slate-400 text-sm font-bold mr-3"),
            A("配置微信公众号 / 站点 API / Webhook 后可一键同步文章 →",
              href="/dadmin/plugins/sync", cls="text-indigo-400 hover:text-indigo-300 text-xs"),
            cls="mt-6 p-4 rounded-2xl border border-slate-800 bg-slate-900/40"
        )
    return Div(
        H3("📡 发布同步", cls="text-white font-bold text-sm mb-1"),
        P("把当前文章（已保存的内容）推送到已启用的渠道；微信进入草稿箱，需到公众号后台确认发布。",
          cls="text-slate-600 text-xs mb-3"),
        Div(
            *[Button(f"同步到{DAWN_CHANNELS[ch]}", type="button", cls=DAWN_BTN_GHOST + " mr-2 mb-2",
                     hx_post="/dadmin/plugins/sync/push",
                     hx_vals=f'{{"post_id":{post_id},"channel":"{ch}"}}',
                     hx_target="#sync-push-result", hx_swap="innerHTML")
              for ch in enabled],
            cls="flex flex-wrap"
        ),
        Div(id="sync-push-result", cls="mt-1 min-h-[20px]"),
        cls="mt-6 p-5 rounded-2xl border border-slate-800 bg-slate-900/40"
    )

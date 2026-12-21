# ============================================================
# DawnCMS — 独立博客内容管理系统
# Copyright (c) 2026 DawnCMS. All rights reserved.
# ============================================================
# routes/admin/auth.py
# 后台登录 / 退出：数据库凭证 + IP 限流 + 登录审计 + 会话轮换

from fasthtml.common import *

from services.dawn_admin_service import (
    dawn_authenticate_admin, dawn_log_admin_login,
    dawn_login_lock_remaining, dawn_record_login_fail, dawn_clear_login_fails,
)
from dawn_config import dawn_site_name

from .dawn_shell import _dawn_require_admin, _dawn_msg, DAWN_INPUT, DAWN_LABEL, DAWN_BTN

_DAWN_LOGIN_ERRORS = {
    "bad": "用户名或密码错误",
    "expired": "登录状态已失效，请重新登录",
}


def _dawn_client_ip(request) -> str:
    # 反代后置信 X-Forwarded-For 第一段；直连回退 socket 地址
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return fwd or (request.client.host if request.client else "")


def dawn_setup(app):
    @app.get("/dadmin/login")
    async def admin_login(session, error: str = "", wait: str = ""):
        if _dawn_require_admin(session):
            return RedirectResponse("/dadmin")
        if error == "locked":
            msg = _dawn_msg(f"尝试次数过多，账号已临时锁定，请 {wait or '15'} 分钟后再试", ok=False)
        else:
            text = _DAWN_LOGIN_ERRORS.get(error, "")
            msg = _dawn_msg(text, ok=False) if text else None
        return Html(
            Head(
                Meta(charset="utf-8"),
                Title(f"登录 - {dawn_site_name()}"),
                Script(src="https://cdn.tailwindcss.com"),
                Style("body{background:#020617}"),
            ),
            Body(
                Div(
                    Form(
                        H1("🔐 博客后台登录", cls="text-white font-black text-xl mb-6 text-center"),
                        msg,
                        Label("用户名", cls=DAWN_LABEL),
                        Input(type="text", name="username", placeholder="admin", required=True,
                              autocomplete="username", cls=DAWN_INPUT + " mb-4"),
                        Label("密码", cls=DAWN_LABEL),
                        Input(type="password", name="password", placeholder="管理密码", required=True,
                              autocomplete="current-password", cls=DAWN_INPUT),
                        Button("登录", type="submit", cls=DAWN_BTN + " w-full mt-5"),
                        method="post", action="/dadmin/login",
                        cls="w-full max-w-sm p-8 rounded-2xl border border-slate-800 bg-slate-900/60"
                    ),
                    cls="min-h-screen flex items-center justify-center px-6"
                )
            ),
            lang="zh-CN"
        )

    @app.post("/dadmin/login")
    async def admin_login_post(request, session, username: str = "", password: str = ""):
        ip = _dawn_client_ip(request)
        ua = request.headers.get("user-agent", "")
        username = (username or "").strip()

        remaining = dawn_login_lock_remaining(ip)
        if remaining:
            await dawn_log_admin_login(username, ip, ua, False, "锁定期间尝试登录")
            return RedirectResponse(f"/dadmin/login?error=locked&wait={max(1, remaining // 60)}", status_code=303)

        ok, msg, admin = await dawn_authenticate_admin(username, password)
        if not ok:
            dawn_record_login_fail(ip)
            await dawn_log_admin_login(username, ip, ua, False, msg)
            remaining = dawn_login_lock_remaining(ip)
            if remaining:
                return RedirectResponse(f"/dadmin/login?error=locked&wait={max(1, remaining // 60)}", status_code=303)
            return RedirectResponse("/dadmin/login?error=bad", status_code=303)

        dawn_clear_login_fails(ip)
        await dawn_log_admin_login(username, ip, ua, True, "登录成功")
        session.clear()  # 会话轮换：防止会话固定
        session["is_admin"] = True
        session["admin_id"] = admin["id"]
        session["admin_name"] = admin["username"]
        session["admin_pv"] = admin.get("password_version") or 1
        return RedirectResponse("/dadmin", status_code=303)

    @app.get("/dadmin/logout")
    async def admin_logout(session):
        for key in ("is_admin", "admin_id", "admin_name", "admin_pv"):
            session.pop(key, None)
        return RedirectResponse("/")

# ============================================================
# DawnCMS — 独立博客内容管理系统
# Copyright (c) 2026 DawnCMS. All rights reserved.
# ============================================================
# routes/admin/auth.py
# 后台登录 / 退出 / 忘记密码：数据库凭证 + IP 限流 + 登录审计 + 会话轮换

import time

from fasthtml.common import *

from services.dawn_admin_service import (
    dawn_authenticate_admin, dawn_log_admin_login,
    dawn_login_lock_remaining, dawn_record_login_fail, dawn_clear_login_fails,
    dawn_get_first_admin_with_email, dawn_create_admin_token,
    dawn_consume_admin_token, dawn_set_admin_password,
    dawn_get_admin_login_state, dawn_totp_verify, dawn_is_known_ip,
    dawn_get_admin, dawn_clear_totp,
)
from services.dawn_email_service import DawnEmailService
from dawn_config import dawn_site_name

from .dawn_shell import _dawn_require_admin, _dawn_msg, DAWN_INPUT, DAWN_LABEL, DAWN_BTN, DAWN_BTN_GHOST

DAWN_SESSION_DAYS = 7          # 默认会话有效期
DAWN_REMEMBER_DAYS = 30        # 勾选「保持登录」后

_DAWN_LOGIN_ERRORS = {
    "bad": "用户名或密码错误",
    "expired": "登录状态已失效，请重新登录",
}


def _dawn_client_ip(request) -> str:
    # 反代后置信 X-Forwarded-For 第一段；直连回退 socket 地址
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return fwd or (request.client.host if request.client else "")


def _dawn_login_page(form_body, error_msg: str = ""):
    return Html(
        Head(
            Meta(charset="utf-8"),
            Title(f"登录 - {dawn_site_name()}"),
            Script(src="https://cdn.tailwindcss.com"),
            Style("body{background:#020617}"),
        ),
        Body(
            Div(
                form_body,
                cls="min-h-screen flex items-center justify-center px-6"
            )
        ),
        lang="zh-CN"
    )


async def _dawn_finish_login(request, session, admin: dict, remember: str):
    """完整登录成功：审计 + 新 IP 提醒 + 会话轮换"""
    ip = _dawn_client_ip(request)
    ua = request.headers.get("user-agent", "")
    known_ip = await dawn_is_known_ip(ip)
    dawn_clear_login_fails(ip)
    await dawn_log_admin_login(admin["username"], ip, ua, True, "登录成功")
    days = DAWN_REMEMBER_DAYS if remember == "1" else DAWN_SESSION_DAYS
    session.clear()  # 会话轮换：防止会话固定
    session["is_admin"] = True
    session["admin_id"] = admin["id"]
    session["admin_name"] = admin["username"]
    session["admin_pv"] = admin.get("password_version") or 1
    session["admin_exp"] = int(time.time()) + days * 24 * 3600
    if not known_ip:
        full = await dawn_get_admin(admin["id"])
        if full and full.get("email"):
            await DawnEmailService.send_admin_login_alert(full["email"], ip, ua)
    return RedirectResponse("/dadmin", status_code=303)


def dawn_setup(app):
    @app.get("/dadmin/login")
    async def admin_login(session, error: str = "", wait: str = "", reset: str = ""):
        if _dawn_require_admin(session):
            return RedirectResponse("/dadmin")
        if error == "locked":
            msg = _dawn_msg(f"尝试次数过多，账号已临时锁定，请 {wait or '15'} 分钟后再试", ok=False)
        elif reset:
            msg = _dawn_msg("密码已重置，请使用新密码登录")
        else:
            text = _DAWN_LOGIN_ERRORS.get(error, "")
            msg = _dawn_msg(text, ok=False) if text else None
        return _dawn_login_page(Form(
            H1("🔐 博客后台登录", cls="text-white font-black text-xl mb-6 text-center"),
            msg,
            Label("用户名", cls=DAWN_LABEL),
            Input(type="text", name="username", placeholder="admin", required=True,
                  autocomplete="username", cls=DAWN_INPUT + " mb-4"),
            Label("密码", cls=DAWN_LABEL),
            Input(type="password", name="password", placeholder="管理密码", required=True,
                  autocomplete="current-password", cls=DAWN_INPUT + " mb-3"),
            Label(
                Input(type="checkbox", name="remember", value="1", cls="mr-2 accent-indigo-500"),
                Span(f"保持登录 {DAWN_REMEMBER_DAYS} 天", cls="text-sm"),
                cls="flex items-center text-slate-400 cursor-pointer select-none",
            ),
            Button("登录", type="submit", cls=DAWN_BTN + " w-full mt-5"),
            Div(A("忘记密码？", href="/dadmin/forgot-password",
                  cls="text-xs text-slate-500 hover:text-indigo-300"), cls="text-center mt-4"),
            method="post", action="/dadmin/login",
            cls="w-full max-w-sm p-8 rounded-2xl border border-slate-800 bg-slate-900/60"
        ))

    @app.post("/dadmin/login")
    async def admin_login_post(request, session, username: str = "", password: str = "", remember: str = ""):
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

        if admin.get("totp_enabled"):
            # 密码通过但未完成二步验证：只挂待验证标记，不发放登录态
            await dawn_log_admin_login(username, ip, ua, False, "密码通过，待二步验证")
            session.clear()
            session["admin_totp_pending"] = admin["id"]
            session["admin_totp_remember"] = "1" if remember == "1" else ""
            return RedirectResponse("/dadmin/login/totp", status_code=303)

        return await _dawn_finish_login(request, session, admin, remember)

    # ---------- TOTP 二步验证 ----------

    @app.get("/dadmin/login/totp")
    async def admin_totp(session, error: str = ""):
        if not (session or {}).get("admin_totp_pending"):
            return RedirectResponse("/dadmin/login")
        return _dawn_login_page(Form(
            H1("🔑 两步验证", cls="text-white font-black text-xl mb-4 text-center"),
            _dawn_msg("验证码不正确，请重试", ok=False) if error else None,
            P("请输入验证器 App 上显示的 6 位验证码。",
              cls="text-xs text-slate-500 mb-5 text-center"),
            Input(type="text", name="code", placeholder="000000", required=True,
                  inputmode="numeric", pattern="[0-9 ]{6,8}", maxlength=8,
                  autocomplete="one-time-code", cls=DAWN_INPUT + " text-center tracking-[0.5em] text-lg"),
            Button("验证", type="submit", cls=DAWN_BTN + " w-full mt-4"),
            Div(A("取消登录", href="/dadmin/logout", cls="text-xs text-slate-500 hover:text-indigo-300"),
                cls="text-center mt-4"),
            method="post", action="/dadmin/login/totp",
            cls="w-full max-w-sm p-8 rounded-2xl border border-slate-800 bg-slate-900/60"
        ))

    @app.post("/dadmin/login/totp")
    async def admin_totp_post(request, session, code: str = ""):
        pending = (session or {}).get("admin_totp_pending")
        if not pending:
            return RedirectResponse("/dadmin/login", status_code=303)
        ip = _dawn_client_ip(request)
        ua = request.headers.get("user-agent", "")
        remaining = dawn_login_lock_remaining(ip)
        if remaining:
            return RedirectResponse(f"/dadmin/login?error=locked&wait={max(1, remaining // 60)}", status_code=303)
        admin = await dawn_get_admin_login_state(pending)
        if not admin or not dawn_totp_verify(admin.get("totp_secret", ""), code):
            dawn_record_login_fail(ip)
            await dawn_log_admin_login(admin["username"] if admin else "", ip, ua, False, "二步验证失败")
            return RedirectResponse("/dadmin/login/totp?error=bad", status_code=303)
        remember = session.get("admin_totp_remember", "")
        return await _dawn_finish_login(request, session, admin, remember)

    @app.get("/dadmin/logout")
    async def admin_logout(session):
        for key in ("is_admin", "admin_id", "admin_name", "admin_pv", "admin_exp",
                    "admin_totp_pending", "admin_totp_remember"):
            session.pop(key, None)
        return RedirectResponse("/")

    # ---------- 忘记密码（邮件重置；未配置管理员邮箱时走 scripts/reset_admin.py） ----------

    @app.get("/dadmin/forgot-password")
    async def admin_forgot(session, sent: str = ""):
        if _dawn_require_admin(session):
            return RedirectResponse("/dadmin")
        if sent:
            return _dawn_login_page(Div(
                H1("📮 检查你的邮箱", cls="text-white font-black text-xl mb-4 text-center"),
                P("如果已配置管理员邮箱，重置链接已发送，1 小时内有效。",
                  cls="text-sm text-slate-400 text-center mb-6"),
                A("返回登录", href="/dadmin/login", cls=DAWN_BTN_GHOST + " block text-center py-2.5"),
                cls="w-full max-w-sm p-8 rounded-2xl border border-slate-800 bg-slate-900/60"
            ))
        return _dawn_login_page(Form(
            H1("🔑 找回管理密码", cls="text-white font-black text-xl mb-4 text-center"),
            P("重置链接将发送到后台「站点 → 安全」配置的管理员邮箱。未配置邮箱时，请在服务器上执行 scripts/reset_admin.py。",
              cls="text-xs text-slate-500 mb-5 leading-relaxed"),
            Button("发送重置邮件", type="submit", cls=DAWN_BTN + " w-full"),
            Div(A("返回登录", href="/dadmin/login", cls="text-xs text-slate-500 hover:text-indigo-300"),
                cls="text-center mt-4"),
            method="post", action="/dadmin/forgot-password",
            cls="w-full max-w-sm p-8 rounded-2xl border border-slate-800 bg-slate-900/60"
        ))

    @app.post("/dadmin/forgot-password")
    async def admin_forgot_post(request):
        ip = _dawn_client_ip(request)
        # 独立限流桶：防止被用作邮件轰炸入口
        if not dawn_login_lock_remaining(ip, "forgot"):
            admin = await dawn_get_first_admin_with_email()
            if admin:
                token = await dawn_create_admin_token(admin["id"], "reset", ttl_minutes=60)
                await DawnEmailService.send_admin_reset_email(admin["email"], token)
                await dawn_log_admin_login(admin["username"], ip, request.headers.get("user-agent", ""),
                                           False, "申请重置密码邮件")
            dawn_record_login_fail(ip, "forgot")
        return RedirectResponse("/dadmin/forgot-password?sent=1", status_code=303)

    @app.get("/dadmin/reset-password")
    async def admin_reset(session, token: str = "", error: str = ""):
        if _dawn_require_admin(session):
            return RedirectResponse("/dadmin")
        msg = _dawn_msg("链接无效或已过期，请重新申请", ok=False) if error else None
        return _dawn_login_page(Form(
            H1("🔐 设置新密码", cls="text-white font-black text-xl mb-6 text-center"),
            msg,
            Input(type="hidden", name="token", value=token),
            Label("新密码（至少 8 位）", cls=DAWN_LABEL),
            Input(type="password", name="password", required=True, minlength=8,
                  autocomplete="new-password", cls=DAWN_INPUT + " mb-3"),
            Label("确认新密码", cls=DAWN_LABEL),
            Input(type="password", name="confirm_password", required=True, minlength=8,
                  autocomplete="new-password", cls=DAWN_INPUT),
            Button("重置密码", type="submit", cls=DAWN_BTN + " w-full mt-5"),
            method="post", action="/dadmin/reset-password",
            cls="w-full max-w-sm p-8 rounded-2xl border border-slate-800 bg-slate-900/60"
        ))

    @app.post("/dadmin/reset-password")
    async def admin_reset_post(request, session, token: str = "", password: str = "", confirm_password: str = ""):
        if password != confirm_password or len(password or "") < 8:
            return RedirectResponse(f"/dadmin/reset-password?token={token}&error=1", status_code=303)
        admin_id = await dawn_consume_admin_token(token, "reset")
        if not admin_id:
            return RedirectResponse(f"/dadmin/reset-password?token={token}&error=1", status_code=303)
        ok, msg, _ = await dawn_set_admin_password(admin_id, password)
        if not ok:
            return RedirectResponse(f"/dadmin/reset-password?token={token}&error=1", status_code=303)
        await dawn_clear_totp(admin_id)  # 找回即证明邮箱归属；同步关闭二步验证防设备丢失死锁
        ip = _dawn_client_ip(request)
        await dawn_log_admin_login("", ip, request.headers.get("user-agent", ""), True, "通过邮件重置密码")
        session.clear()  # 重置后强制重新登录
        return RedirectResponse("/dadmin/login?reset=1", status_code=303)

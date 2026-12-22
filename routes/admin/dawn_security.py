# ============================================================
# DawnCMS — 独立博客内容管理系统
# Copyright (c) 2026 DawnCMS. All rights reserved.
# ============================================================
# routes/admin/security.py
# 安全中心：修改管理密码（改密使其他会话失效）+ 登录审计日志

from fasthtml.common import *

from services.dawn_admin_service import (
    dawn_change_admin_password, dawn_change_admin_username,
    dawn_list_admin_logins, dawn_get_admin_pv,
    dawn_get_admin, dawn_set_admin_email,
    dawn_totp_generate_secret, dawn_totp_uri, dawn_enable_totp, dawn_disable_totp,
    DAWN_LOGIN_MAX_FAILS,
)
from dawn_config import dawn_site_name
from .dawn_shell import (
    _dawn_admin_shell, _dawn_require_admin, _dawn_msg, dawn_register_admin_page,
    DAWN_INPUT, DAWN_LABEL, DAWN_BTN, DAWN_BTN_GHOST,
)

dawn_register_admin_page("站点", "security", "安全", "/dadmin/security", "🔒")

_PWD_ERRORS = {
    "mismatch": "两次输入的新密码不一致",
    "short": "新密码至少 8 位",
}


def _dawn_username_card(admin: dict):
    current = (admin or {}).get("username") or ""
    return Div(
        H2("登录用户名", cls="text-white font-bold text-sm mb-1"),
        P("2-40 位字母（含中文）、数字、下划线、点或短横线。修改后下次登录请使用新用户名。",
          cls="text-xs mb-4", style="color:var(--adm-faint)"),
        Form(
            Label("新用户名", cls=DAWN_LABEL),
            Input(type="text", name="new_username", value=current, required=True,
                  minlength=2, maxlength=40, autocomplete="username", cls=DAWN_INPUT + " mb-3"),
            Label("当前密码（确认身份）", cls=DAWN_LABEL),
            Input(type="password", name="password", required=True,
                  autocomplete="current-password", cls=DAWN_INPUT + " mb-4"),
            Button("更新用户名", type="submit", cls=DAWN_BTN),
            method="post", action="/dadmin/security/username",
        ),
        cls="adm-card p-5"
    )


def _dawn_password_card():
    return Div(
        H2("修改管理密码", cls="text-white font-bold text-sm mb-1"),
        P("修改成功后，其他设备上的登录状态会立即失效。", cls="text-xs mb-4", style="color:var(--adm-faint)"),
        Form(
            Label("当前密码", cls=DAWN_LABEL),
            Input(type="password", name="old_password", required=True, autocomplete="current-password", cls=DAWN_INPUT + " mb-3"),
            Label("新密码（至少 8 位）", cls=DAWN_LABEL),
            Input(type="password", name="new_password", required=True, minlength=8, autocomplete="new-password", cls=DAWN_INPUT + " mb-3"),
            Label("确认新密码", cls=DAWN_LABEL),
            Input(type="password", name="confirm_password", required=True, minlength=8, autocomplete="new-password", cls=DAWN_INPUT + " mb-4"),
            Button("更新密码", type="submit", cls=DAWN_BTN),
            method="post", action="/dadmin/security/password",
        ),
        cls="adm-card p-5"
    )


def _dawn_email_card(admin: dict):
    current = (admin or {}).get("email") or ""
    return Div(
        H2("管理员邮箱", cls="text-white font-bold text-sm mb-1"),
        P("用于登录页「忘记密码」邮件找回。未配置时找回只能走服务器上的 scripts/reset_admin.py。",
          cls="text-xs mb-4", style="color:var(--adm-faint)"),
        Form(
            Label("邮箱地址", cls=DAWN_LABEL),
            Input(type="email", name="email", value=current, placeholder="you@example.com",
                  cls=DAWN_INPUT + " mb-4"),
            Button("保存邮箱", type="submit", cls=DAWN_BTN),
            method="post", action="/dadmin/security/email",
        ),
        cls="adm-card p-5"
    )


def _dawn_totp_card(admin: dict, setup_secret: str = ""):
    enabled = bool((admin or {}).get("totp_enabled"))
    if enabled:
        body = Div(
            P("✅ 已启用。登录时除密码外还需输入验证器上的 6 位验证码。",
              cls="text-sm mb-4", style="color:var(--adm-dim)"),
            Form(
                Label("输入当前密码以停用", cls=DAWN_LABEL),
                Input(type="password", name="password", required=True,
                      autocomplete="current-password", cls=DAWN_INPUT + " mb-4"),
                Button("停用两步验证", type="submit", cls=DAWN_BTN_GHOST),
                method="post", action="/dadmin/security/totp/disable",
            ),
        )
    elif setup_secret:
        grouped = " ".join(setup_secret[i:i + 4] for i in range(0, len(setup_secret), 4))
        body = Div(
            P("1️⃣ 用验证器 App（Google Authenticator / 1Password / 微软 Authenticator 等）添加账号，选择「手动输入密钥」：",
              cls="text-xs mb-2", style="color:var(--adm-dim)"),
            Div(grouped, cls="font-mono text-base tracking-widest text-indigo-300 bg-slate-800/60 rounded-lg px-4 py-3 mb-3 select-all"),
            P("或粘贴完整 URI：", cls="text-xs mb-1", style="color:var(--adm-faint)"),
            Div(dawn_totp_uri(setup_secret, (admin or {}).get("username", "admin"), dawn_site_name()),
                cls="font-mono text-[11px] break-all bg-slate-800/40 rounded-lg px-3 py-2 mb-4 select-all",
                style="color:var(--adm-dim)"),
            Form(
                Label("2️⃣ 输入 App 上显示的 6 位验证码完成启用", cls=DAWN_LABEL),
                Input(type="text", name="code", required=True, inputmode="numeric",
                      pattern="[0-9 ]{6,8}", maxlength=8, autocomplete="one-time-code",
                      cls=DAWN_INPUT + " mb-4"),
                Button("确认启用", type="submit", cls=DAWN_BTN),
                A("取消", href="/dadmin/security?totp=cancel", cls=DAWN_BTN_GHOST + " inline-block ml-2"),
                method="post", action="/dadmin/security/totp/enable",
            ),
        )
    else:
        body = Div(
            P("开启后，登录后台除密码外还需验证器 App 的一次性验证码，密码泄露也不怕被进入。",
              cls="text-sm mb-4", style="color:var(--adm-dim)"),
            Form(
                Button("生成密钥并启用", type="submit", cls=DAWN_BTN),
                method="post", action="/dadmin/security/totp/setup",
            ),
        )
    return Div(
        H2("两步验证（TOTP）", cls="text-white font-bold text-sm mb-1"),
        P("兼容 RFC 6238 标准验证器。设备丢失时可用邮件找回或 scripts/reset_admin.py 重置（会同步关闭两步验证）。",
          cls="text-xs mb-4", style="color:var(--adm-faint)"),
        body,
        cls="adm-card p-5"
    )


def _dawn_login_log_card(logs: list):
    rows = [
        Tr(
            Td("✅" if log["ok"] else "⛔", cls="py-2 pr-3 text-xs"),
            Td(log["username"] or "-", cls="py-2 pr-3 text-sm text-slate-200"),
            Td(log["ip"] or "-", cls="py-2 pr-3 text-xs", style="color:var(--adm-dim)"),
            Td(log["message"] or "", cls="py-2 pr-3 text-xs", style="color:var(--adm-dim)"),
            Td(log["created_at"] or "", cls="py-2 pr-3 text-xs whitespace-nowrap", style="color:var(--adm-faint)"),
            Td((log["user_agent"] or "")[:60], cls="py-2 text-[11px]", style="color:var(--adm-faint)"),
            style="border-bottom:1px solid var(--adm-line)"
        ) for log in logs
    ]
    body = Div("暂无登录记录", cls="py-3 text-sm", style="color:var(--adm-faint)") if not rows else Div(
        Table(*rows, cls="w-full"), cls="overflow-x-auto")
    return Div(
        H2("登录日志", cls="text-white font-bold text-sm mb-1"),
        P(f"最近 {len(logs)} 条。同一 IP 连续失败 {DAWN_LOGIN_MAX_FAILS} 次将锁定 15 分钟。",
          cls="text-xs mb-4", style="color:var(--adm-faint)"),
        body,
        cls="adm-card p-5"
    )


def dawn_setup(app):
    @app.get("/dadmin/security")
    async def admin_security(session, ok: str = "", error: str = "", totp: str = ""):
        if not _dawn_require_admin(session):
            return RedirectResponse("/dadmin/login")
        if totp == "cancel":
            session.pop("totp_setup_secret", None)
            return RedirectResponse("/dadmin/security", status_code=303)
        logs = await dawn_list_admin_logins(50)
        admin = await dawn_get_admin(session.get("admin_id", 0))
        msg = None
        if ok == "1":
            msg = _dawn_msg("密码已更新，其他设备的登录已失效")
        elif ok == "username":
            msg = _dawn_msg("登录用户名已更新")
        elif ok == "email":
            msg = _dawn_msg("管理员邮箱已保存")
        elif ok == "totp_on":
            msg = _dawn_msg("两步验证已启用，下次登录需输入验证码")
        elif ok == "totp_off":
            msg = _dawn_msg("两步验证已停用")
        elif error:
            msg = _dawn_msg(_PWD_ERRORS.get(error, error), ok=False)
        content = Div(
            msg,
            Div(
                Div(
                    _dawn_username_card(admin),
                    _dawn_password_card(),
                    _dawn_email_card(admin),
                    _dawn_totp_card(admin, session.get("totp_setup_secret", "")),
                    cls="space-y-4"
                ),
                _dawn_login_log_card(logs),
                cls="grid grid-cols-1 xl:grid-cols-2 gap-4 items-start"
            ),
        )
        return _dawn_admin_shell("security", content)

    @app.post("/dadmin/security/username")
    async def admin_change_username(session, new_username: str = "", password: str = ""):
        if not _dawn_require_admin(session):
            return RedirectResponse("/dadmin/login")
        ok, msg = await dawn_change_admin_username(session.get("admin_id", 0), new_username, password)
        if not ok:
            return RedirectResponse(f"/dadmin/security?error={msg}", status_code=303)
        session["admin_name"] = (new_username or "").strip()
        return RedirectResponse("/dadmin/security?ok=username", status_code=303)

    @app.post("/dadmin/security/email")
    async def admin_save_email(session, email: str = ""):
        if not _dawn_require_admin(session):
            return RedirectResponse("/dadmin/login")
        ok, msg = await dawn_set_admin_email(session.get("admin_id", 0), email)
        if not ok:
            return RedirectResponse(f"/dadmin/security?error={msg}", status_code=303)
        return RedirectResponse("/dadmin/security?ok=email", status_code=303)

    @app.post("/dadmin/security/totp/setup")
    async def admin_totp_setup(session):
        if not _dawn_require_admin(session):
            return RedirectResponse("/dadmin/login")
        session["totp_setup_secret"] = dawn_totp_generate_secret()
        return RedirectResponse("/dadmin/security", status_code=303)

    @app.post("/dadmin/security/totp/enable")
    async def admin_totp_enable(session, code: str = ""):
        if not _dawn_require_admin(session):
            return RedirectResponse("/dadmin/login")
        secret = session.get("totp_setup_secret", "")
        if not secret:
            return RedirectResponse("/dadmin/security", status_code=303)
        ok, msg = await dawn_enable_totp(session.get("admin_id", 0), secret, code)
        if not ok:
            return RedirectResponse(f"/dadmin/security?error={msg}", status_code=303)
        session.pop("totp_setup_secret", None)
        return RedirectResponse("/dadmin/security?ok=totp_on", status_code=303)

    @app.post("/dadmin/security/totp/disable")
    async def admin_totp_disable(session, password: str = ""):
        if not _dawn_require_admin(session):
            return RedirectResponse("/dadmin/login")
        ok, msg = await dawn_disable_totp(session.get("admin_id", 0), password)
        if not ok:
            return RedirectResponse(f"/dadmin/security?error={msg}", status_code=303)
        return RedirectResponse("/dadmin/security?ok=totp_off", status_code=303)

    @app.post("/dadmin/security/password")
    async def admin_change_password(session, old_password: str = "", new_password: str = "", confirm_password: str = ""):
        if not _dawn_require_admin(session):
            return RedirectResponse("/dadmin/login")
        if new_password != confirm_password:
            return RedirectResponse("/dadmin/security?error=mismatch", status_code=303)
        ok, msg, new_pv = await dawn_change_admin_password(session.get("admin_id", 0), old_password, new_password)
        if not ok:
            return RedirectResponse(f"/dadmin/security?error={msg}", status_code=303)
        # 当前会话同步新版本号，避免改密后自己被守卫踢出
        session["admin_pv"] = new_pv or await dawn_get_admin_pv(session.get("admin_id", 0))
        return RedirectResponse("/dadmin/security?ok=1", status_code=303)

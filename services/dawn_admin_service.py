# ============================================================
# DawnCMS — 独立博客内容管理系统
# Copyright (c) 2026 DawnCMS. All rights reserved.
# ============================================================
# services/admin_service.py
# 管理员账号：入库凭证（PBKDF2）/ 登录限流 / 登录审计 / 改密与会话失效
#
# 凭证模型：首次启动用环境变量 BLOG_ADMIN_PASSWORD 播种 admins 表，
# 之后登录只校验数据库哈希，环境变量不再参与运行时认证。
# 会话失效：改密会递增 password_version，持有旧版本号的会话被守卫拦截。

import time
from datetime import datetime

import aiosqlite

from blog.dawn_factory import dawn_get_blog_db
from dawn_config import DAWN_ADMIN_PASSWORD
from services.dawn_member_service import _dawn_hash_password, _dawn_verify_password

DAWN_ADMIN_DEFAULT_USER = "admin"
DAWN_LOGIN_MAX_FAILS = 5          # 窗口内允许的最大失败次数
DAWN_LOGIN_LOCK_SECONDS = 15 * 60  # 达到上限后的锁定时长

# 登录限流：单机内存滑动窗口（{ip: [失败时间戳...]}），进程重启即清零，可接受
_DAWN_LOGIN_FAILS: dict[str, list[float]] = {}
# 初始密码未修改标记：启动播种/改密时维护，后台壳同步读取（避免每页查库）
_DAWN_INITIAL_FLAG = False


def dawn_using_initial_password() -> bool:
    return _DAWN_INITIAL_FLAG


def _dawn_now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


async def dawn_seed_admin() -> None:
    """启动时调用：admins 为空则用环境变量密码播种默认管理员；并刷新初始密码标记"""
    global _DAWN_INITIAL_FLAG
    db = await dawn_get_blog_db()
    try:
        count = (await (await db.execute("SELECT COUNT(*) FROM admins")).fetchone())[0]
        if count == 0:
            await db.execute(
                "INSERT INTO admins (username, password_hash, is_initial) VALUES (?, ?, 1)",
                (DAWN_ADMIN_DEFAULT_USER, _dawn_hash_password(DAWN_ADMIN_PASSWORD)),
            )
            await db.commit()
            print(f"✅ 已播种默认管理员账号 {DAWN_ADMIN_DEFAULT_USER}（请尽快在后台修改初始密码）")
        row = await (await db.execute("SELECT COUNT(*) FROM admins WHERE is_initial=1")).fetchone()
        _DAWN_INITIAL_FLAG = bool(row[0])
    finally:
        await db.close()


async def dawn_authenticate_admin(username: str, password: str) -> tuple[bool, str, dict | None]:
    username = (username or "").strip()[:40]
    db = await dawn_get_blog_db()
    db.row_factory = aiosqlite.Row
    try:
        row = await (await db.execute("SELECT * FROM admins WHERE username=?", (username,))).fetchone()
        if not row:
            return False, "账号不存在", None
        admin = dict(row)
        if not _dawn_verify_password(password or "", admin.get("password_hash", "")):
            return False, "密码错误", None
        await db.execute("UPDATE admins SET last_login_at=? WHERE id=?", (_dawn_now(), admin["id"]))
        await db.commit()
        return True, "登录成功", admin
    finally:
        await db.close()


async def dawn_get_admin_pv(admin_id: int) -> int | None:
    """会话版本号：改密后旧会话版本失效；账号不存在返回 None"""
    db = await dawn_get_blog_db()
    try:
        row = await (await db.execute("SELECT password_version FROM admins WHERE id=?", (int(admin_id),))).fetchone()
        return row[0] if row else None
    finally:
        await db.close()


async def dawn_change_admin_password(admin_id: int, old_password: str, new_password: str) -> tuple[bool, str, int]:
    """验证旧密码后改密，递增 password_version 使其他会话失效。返回 (成功, 消息, 新版本号)"""
    global _DAWN_INITIAL_FLAG
    if len(new_password or "") < 8:
        return False, "新密码至少 8 位", 0
    db = await dawn_get_blog_db()
    db.row_factory = aiosqlite.Row
    try:
        row = await (await db.execute("SELECT * FROM admins WHERE id=?", (int(admin_id),))).fetchone()
        if not row:
            return False, "账号不存在", 0
        admin = dict(row)
        if not _dawn_verify_password(old_password or "", admin.get("password_hash", "")):
            return False, "当前密码不正确", 0
        new_pv = int(admin.get("password_version") or 1) + 1
        await db.execute(
            "UPDATE admins SET password_hash=?, password_version=?, is_initial=0 WHERE id=?",
            (_dawn_hash_password(new_password), new_pv, admin["id"]),
        )
        await db.commit()
        _DAWN_INITIAL_FLAG = False
        return True, "密码已更新，其他设备的登录已失效", new_pv
    finally:
        await db.close()


async def dawn_reset_admin_password_cli(new_password: str) -> tuple[bool, str]:
    """CLI 找回：重置第一个管理员（无则创建）的密码。不校验旧密码，仅限服务器本机执行"""
    global _DAWN_INITIAL_FLAG
    if len(new_password or "") < 8:
        return False, "新密码至少 8 位"
    db = await dawn_get_blog_db()
    db.row_factory = aiosqlite.Row
    try:
        row = await (await db.execute("SELECT id, password_version FROM admins ORDER BY id LIMIT 1")).fetchone()
        if row:
            await db.execute(
                "UPDATE admins SET password_hash=?, password_version=?, is_initial=0 WHERE id=?",
                (_dawn_hash_password(new_password), int(row["password_version"] or 1) + 1, row["id"]),
            )
        else:
            await db.execute(
                "INSERT INTO admins (username, password_hash, is_initial) VALUES (?, ?, 0)",
                (DAWN_ADMIN_DEFAULT_USER, _dawn_hash_password(new_password)),
            )
        await db.commit()
        _DAWN_INITIAL_FLAG = False
        return True, "管理员密码已重置，所有旧会话已失效"
    finally:
        await db.close()


# ---------- 登录限流（内存滑动窗口） ----------

def _dawn_prune_fails(ip: str) -> list[float]:
    now = time.time()
    fails = [t for t in _DAWN_LOGIN_FAILS.get(ip, []) if now - t < DAWN_LOGIN_LOCK_SECONDS]
    if fails:
        _DAWN_LOGIN_FAILS[ip] = fails
    else:
        _DAWN_LOGIN_FAILS.pop(ip, None)
    return fails


def dawn_login_lock_remaining(ip: str) -> int:
    """距解锁的秒数；0 表示未锁定"""
    fails = _dawn_prune_fails(ip)
    if len(fails) < DAWN_LOGIN_MAX_FAILS:
        return 0
    return max(1, int(fails[0] + DAWN_LOGIN_LOCK_SECONDS - time.time()))


def dawn_record_login_fail(ip: str) -> None:
    fails = _dawn_prune_fails(ip)
    fails.append(time.time())
    _DAWN_LOGIN_FAILS[ip] = fails


def dawn_clear_login_fails(ip: str) -> None:
    _DAWN_LOGIN_FAILS.pop(ip, None)


# ---------- 登录审计 ----------

async def dawn_log_admin_login(username: str, ip: str, user_agent: str, ok: bool, message: str = "") -> None:
    db = await dawn_get_blog_db()
    try:
        await db.execute(
            "INSERT INTO admin_login_log (username, ip, user_agent, ok, message, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            ((username or "")[:40], (ip or "")[:45], (user_agent or "")[:200], 1 if ok else 0, (message or "")[:80], _dawn_now()),
        )
        await db.commit()
    finally:
        await db.close()


async def dawn_list_admin_logins(limit: int = 50) -> list:
    db = await dawn_get_blog_db()
    db.row_factory = aiosqlite.Row
    try:
        rows = await (await db.execute(
            "SELECT username, ip, user_agent, ok, message, created_at FROM admin_login_log ORDER BY id DESC LIMIT ?",
            (int(limit),))).fetchall()
        return [dict(r) for r in rows]
    finally:
        await db.close()

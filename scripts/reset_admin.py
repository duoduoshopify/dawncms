#!/usr/bin/env python3
# ============================================================
# DawnCMS — 独立博客内容管理系统
# Copyright (c) 2026 DawnCMS. All rights reserved.
# ============================================================
# scripts/reset_admin.py
# 管理员密码找回（在服务器本机执行，不校验旧密码）：
#   venv/bin/python scripts/reset_admin.py            # 生成随机新密码并打印
#   venv/bin/python scripts/reset_admin.py '新密码'    # 指定新密码（至少 8 位）
# 重置后所有已登录会话失效，需用新密码重新登录。

import asyncio
import secrets
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from services.dawn_admin_service import dawn_reset_admin_password_cli


async def main() -> int:
    password = sys.argv[1] if len(sys.argv) > 1 else ""
    if not password:
        alphabet = string.ascii_letters + string.digits
        password = "".join(secrets.choice(alphabet) for _ in range(16))
        print(f"已生成随机密码: {password}")
        print("请立即登录后台「站点 → 安全」修改为自己的密码。\n")
    ok, msg = await dawn_reset_admin_password_cli(password)
    print(("✅ " if ok else "❌ ") + msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

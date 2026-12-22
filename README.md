# DawnCMS v2 (Open-Core Community Edition)

现代可扩展的混合架构 Python CMS（**FastAPI + SQLAlchemy 2.0 Async + Alembic + Sandboxed Jinja2 Theme Engine + HTMX Admin**）。

## 核心特性

- **Hybrid 架构**：前台开箱即用的 Shopify 风格主题包引擎（`theme.json` + `vars.json` + `extends` 继承 + 沙盒 Jinja2），同时内置完整 `/api/v1/` Headless REST API（自动 OpenAPI 文档）
- **PostgreSQL 16+ 原生默认**：默认采用 `PostgreSQL + asyncpg` 异步连接池（自动兼容 `postgres://` / `postgresql://` DSN），`docker compose up -d` 开箱即用；缓存/存储/队列均采用 Protocol 抽象，可一键接入 Redis 与 S3
- **安全内建**：Argon2id 密码哈希（兼容旧 PBKDF2）、显式 CSRF Token、SSRF 私网/元数据拦截、`nh3` HTML 白名单消毒、信任代理 IP 限流、TOTP 二步验证、RBAC 权限模型
- **真插件 SDK**：声明式 `plugin.json` + `PluginContext` + `EventBus` + `Schema-Driven UI`（插件无需写前端即可生成后台配置页）
- **Open-Core 双仓库设计**：作为 `dawncms` 核心包被私有商业版 `../dawncms-pro` 引用，挂载嵌入式 React SPA 后台与 Pro 插件

## 快速开始

```bash
python3.12 -m venv venv
source venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
dawncms migrate
dawncms serve --port 5020
```

- 前台：http://localhost:5020/
- 后台（HTMX 社区版）：http://localhost:5020/dadmin
- OpenAPI 文档：http://localhost:5020/api/docs

"""DawnCMS v2 CLI (serve / migrate / reset-admin)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import click
import uvicorn

from dawncms.core.config import get_settings
from dawncms.core.database import Database
from dawncms.modules.identity.service import IdentityService


@click.group()
def cli() -> None:
    """DawnCMS v2 management CLI."""


@cli.command()
@click.option("--host", default=None, help="Bind host")
@click.option("--port", default=None, type=int, help="Bind port")
@click.option("--workers", default=1, type=int, help="Uvicorn worker count")
@click.option("--reload", "use_reload", is_flag=True, default=False, help="Enable auto-reload in dev")
def serve(host: str | None, port: int | None, workers: int, use_reload: bool) -> None:
    """Start the DawnCMS server (supports --factory and multi-worker mode)."""
    cfg = get_settings()
    uvicorn.run(
        "dawncms.app:create_app",
        factory=True,
        host=host or cfg.host,
        port=port or cfg.port,
        workers=1 if use_reload else workers,
        reload=use_reload,
    )


@cli.command()
def migrate() -> None:
    """Run Alembic database migrations to head."""
    from alembic import command
    from alembic.config import Config

    alembic_cfg = Config("alembic.ini")
    command.upgrade(alembic_cfg, "head")
    click.echo("Migrations applied to head.")


@cli.command("reset-admin")
@click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
def reset_admin(password: str) -> None:
    """Reset the owner account password & disable TOTP."""
    if len(password) < 8:
        raise click.ClickException("Password must be at least 8 characters.")

    async def _run() -> None:
        cfg = get_settings()
        db = Database(cfg.database_url)
        await db.create_all()
        async with db.session_factory() as sess:
            svc = IdentityService(sess, cfg)
            user = await svc.reset_owner_password_cli(password)
            click.echo(f"Owner '{user.username}' password reset (TOTP disabled, old sessions invalidated).")
        await db.dispose()

    asyncio.run(_run())


@cli.command("import-v1")
@click.argument("v1_db", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--uploads-dir", type=click.Path(exists=True, file_okay=False, path_type=Path), default=None, help="Optional v1 static/uploads directory to copy into v2 upload_dir")
@click.option("--dry-run", is_flag=True, default=False, help="Parse and validate migration without committing to v2 DB")
def import_v1(v1_db: Path, uploads_dir: Path | None, dry_run: bool) -> None:
    """One-click idempotent migration from DawnCMS v1 blog.db (read-only) to v2."""
    from dawncms.migrator.v1_import import import_v1_database

    async def _run() -> None:
        cfg = get_settings()
        db = Database(cfg.database_url)
        try:
            report = await import_v1_database(v1_db, db, cfg, uploads_src_dir=uploads_dir, dry_run=dry_run)
        finally:
            await db.dispose()
        mode = " [DRY RUN]" if dry_run else ""
        click.echo(f"DawnCMS v1 -> v2 migration completed{mode}:")
        for k, v in report.as_dict().items():
            if k != "skipped":
                click.echo(f"  - {k}: {v}")
        if report.skipped:
            click.echo(f"  - skipped ({len(report.skipped)}): {report.skipped[:5]}")

    asyncio.run(_run())


if __name__ == "__main__":
    cli()

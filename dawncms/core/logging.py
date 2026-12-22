"""Structured logging via structlog (replaces raw print calls)."""

from __future__ import annotations

import logging
import sys

import structlog


def setup_logging(env: str = "development") -> None:
    level = logging.INFO if env == "production" else logging.DEBUG
    logging.basicConfig(format="%(message)s", stream=sys.stdout, level=level)
    for noisy in ("aiosqlite", "sqlalchemy.engine", "httpcore", "httpx", "multipart", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    processors: list = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    if env == "production":
        processors.append(structlog.processors.JSONRenderer())
    else:
        processors.append(structlog.dev.ConsoleRenderer())

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str = "dawncms"):
    return structlog.get_logger(name)

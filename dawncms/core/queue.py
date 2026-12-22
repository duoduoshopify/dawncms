"""Async TaskQueue protocol with lightweight in-process worker default."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from dawncms.core.logging import get_logger

log = get_logger("dawncms.queue")

TaskHandler = Callable[..., Awaitable[Any]]


class TaskQueue(Protocol):
    def register(self, name: str, handler: TaskHandler) -> None: ...
    async def enqueue(self, name: str, *args: Any, **kwargs: Any) -> None: ...
    async def start(self) -> None: ...
    async def stop(self) -> None: ...


class InProcessQueue:
    """Zero-dependency async background worker for single-node setups.

    Enterprise deployments can swap in an ARQ/Redis implementation behind the same TaskQueue protocol.
    """

    def __init__(self, maxsize: int = 1000) -> None:
        self._handlers: dict[str, TaskHandler] = {}
        self._queue: asyncio.Queue[tuple[str, tuple[Any, ...], dict[str, Any]]] = asyncio.Queue(maxsize=maxsize)
        self._worker_task: asyncio.Task | None = None
        self._running = False

    def register(self, name: str, handler: TaskHandler) -> None:
        self._handlers[name] = handler

    async def enqueue(self, name: str, *args: Any, **kwargs: Any) -> None:
        if not self._running:
            handler = self._handlers.get(name)
            if handler:
                await handler(*args, **kwargs)
            return
        await self._queue.put((name, args, kwargs))

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._worker_task = asyncio.create_task(self._loop(), name="dawncms-task-worker")

    async def stop(self) -> None:
        self._running = False
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None

    async def _loop(self) -> None:
        while self._running:
            try:
                name, args, kwargs = await self._queue.get()
            except asyncio.CancelledError:
                break
            try:
                handler = self._handlers.get(name)
                if not handler:
                    log.warning("queue.unknown_task", task=name)
                else:
                    await handler(*args, **kwargs)
            except Exception:
                log.exception("queue.task_failed", task=name)
            finally:
                self._queue.task_done()

"""Priority-ordered sync/async HookRegistry for theme & plugin extensibility."""

from __future__ import annotations

import inspect
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dawncms.core.logging import get_logger

log = get_logger("dawncms.hooks")


@dataclass(slots=True)
class _HookEntry:
    priority: int
    owner: str
    func: Callable[..., Any]


class HookRegistry:
    def __init__(self) -> None:
        self._hooks: dict[str, list[_HookEntry]] = defaultdict(list)

    def register(self, name: str, func: Callable[..., Any], *, priority: int = 100, owner: str = "core") -> None:
        entries = self._hooks[name]
        entries.append(_HookEntry(priority=priority, owner=owner, func=func))
        entries.sort(key=lambda e: e.priority)

    def unregister_owner(self, owner: str) -> None:
        for name in list(self._hooks.keys()):
            self._hooks[name] = [e for e in self._hooks[name] if e.owner != owner]

    async def collect(self, name: str, **kwargs: Any) -> list[Any]:
        results: list[Any] = []
        for entry in list(self._hooks.get(name, [])):
            try:
                res = entry.func(**kwargs)
                if inspect.isawaitable(res):
                    res = await res
                if res is not None:
                    results.append(res)
            except Exception:
                log.exception("hooks.failed", hook=name, owner=entry.owner)
        return results

    def collect_sync(self, name: str, **kwargs: Any) -> list[Any]:
        results: list[Any] = []
        for entry in list(self._hooks.get(name, [])):
            if inspect.iscoroutinefunction(entry.func):
                continue
            try:
                res = entry.func(**kwargs)
                if res is not None:
                    results.append(res)
            except Exception:
                log.exception("hooks.sync_failed", hook=name, owner=entry.owner)
        return results

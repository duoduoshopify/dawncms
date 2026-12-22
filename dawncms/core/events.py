"""Typed domain EventBus decoupling core modules from plugins."""

from __future__ import annotations

import inspect
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from dawncms.core.logging import get_logger

log = get_logger("dawncms.events")


@dataclass(slots=True)
class DomainEvent:
    site_id: int = 1
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(slots=True)
class EntryCreated(DomainEvent):
    entry_id: int = 0
    slug: str = ""
    content_type: str = "post"


@dataclass(slots=True)
class EntryUpdated(DomainEvent):
    entry_id: int = 0
    slug: str = ""
    changed_fields: list[str] = field(default_factory=list)


@dataclass(slots=True)
class EntryPublished(DomainEvent):
    entry_id: int = 0
    slug: str = ""
    title: str = ""
    content_type: str = "post"


@dataclass(slots=True)
class EntryDeleted(DomainEvent):
    entry_id: int = 0
    slug: str = ""


@dataclass(slots=True)
class MemberRegistered(DomainEvent):
    member_id: int = 0
    email: str = ""


class EventBus:
    def __init__(self) -> None:
        self._subscribers: dict[type[DomainEvent], list[Callable[[Any], Any]]] = defaultdict(list)

    def subscribe(self, event_type: type[DomainEvent], handler: Callable[[Any], Any]) -> None:
        self._subscribers[event_type].append(handler)

    def unsubscribe(self, event_type: type[DomainEvent], handler: Callable[[Any], Any]) -> None:
        handlers = self._subscribers.get(event_type, [])
        if handler in handlers:
            handlers.remove(handler)

    async def publish(self, event: DomainEvent) -> None:
        for handler in list(self._subscribers.get(type(event), [])):
            try:
                res = handler(event)
                if inspect.isawaitable(res):
                    await res
            except Exception:
                log.exception("events.handler_error", event=type(event).__name__, handler=getattr(handler, "__name__", str(handler)))

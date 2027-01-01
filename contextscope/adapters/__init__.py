"""Adapter registry for decoupling agent trace formats from core analysis."""
from __future__ import annotations

from typing import Callable

from ..privacy import Rejected
from .base import Capabilities, TraceAdapter
from .codex import CodexAdapter
from .generic import GenericJSONLAdapter

ADAPTERS: dict[str, Callable[[], TraceAdapter]] = {
    "codex": CodexAdapter,
    "generic": GenericJSONLAdapter,
}


def get_adapter(name: str = "codex") -> TraceAdapter:
    factory = ADAPTERS.get(name)
    if factory is None:
        raise Rejected("unknown_adapter")
    return factory()


__all__ = [
    "ADAPTERS",
    "Capabilities",
    "CodexAdapter",
    "GenericJSONLAdapter",
    "TraceAdapter",
    "get_adapter",
]

"""Trace adapter protocol and explicit capability declarations."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from ..privacy import Event


@dataclass(frozen=True, slots=True)
class Capabilities:
    """Explicit feature flags declared by each agent trace adapter.

    Analyses whose required capability is False report status='unavailable'
    instead of silently emitting zeros.
    """

    reliable_response_id: bool = True
    cache_usage: bool = True
    compaction_markers: bool = True
    task_timing: bool = True
    tool_payloads: bool = True

    def to_dict(self) -> dict[str, bool]:
        return asdict(self)


class TraceAdapter(Protocol):
    name: str
    capabilities: Capabilities

    def discover(self, source: Path, before: date | None = None) -> list[Path]:
        """Return regular trace files in deterministic order."""
        ...

    def reset_file(self) -> None:
        """Reset per-file cursor state (such as active thread/turn) before reading."""
        ...

    def project(
        self, row: dict[str, Any], file: int, line: int, size: int
    ) -> Event | None:
        """Project one raw JSON object into an anonymous closed-schema Event."""
        ...

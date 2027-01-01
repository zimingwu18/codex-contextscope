"""Fail-closed local read and atomic, no-overwrite export."""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from random import Random
from typing import Any, Iterable

from .adapters import get_adapter
from .privacy import (
    Event,
    Limits,
    Rejected,
    lines,
    privacy_check,
    safe_path,
)


def _object(items: list[tuple[str, Any]]) -> dict[str, Any]:
    # Duplicate JSON keys could hide rejected fields from the verifier.
    d = dict(items)
    if len(d) != len(items):
        raise Rejected("duplicate_key")
    return d


def selected_sources(
    source: Path, before: date | None = None, *, adapter: str = "codex"
) -> list[Path]:
    return get_adapter(adapter).discover(source, before)


def _read(
    source: Path,
    limits: Limits,
    projected: bool,
    before: date | None = None,
    adapter: str = "codex",
) -> list[Event]:
    file = line = 0
    events: list[Event] = []
    impl = get_adapter(adapter)
    try:
        if projected and not source.name.endswith(".events.jsonl"):
            raise Rejected("unsupported_projection")
        paths = [safe_path(source)] if projected else impl.discover(source, before)
        for file, path in enumerate(paths, 1):
            impl.reset_file()
            line = 0
            for line, b in enumerate(lines(path, limits), 1):
                obj = json.loads(b, object_pairs_hook=_object)
                e = (
                    privacy_check(obj)
                    if projected
                    else impl.project(obj, file, line, len(b))
                )
                if e is not None:
                    if len(events) >= limits.events:
                        raise Rejected("event_limit")
                    events.append(e)
            if not line:
                raise Rejected("empty_file")
        if not events:
            raise Rejected("no_events")
        if not projected:
            # File names are not chronological across branches. Use one batch epoch.
            start = min((e.ms for e in events if e.ms is not None), default=0)
            for index, e in enumerate(events):
                if e.ms is not None:
                    e = replace(e, ms=e.ms - start)
                events[index] = privacy_check(asdict(e))
        return events
    except Exception as exc:
        code = str(exc) if isinstance(exc, Rejected) else "invalid_or_unreadable"
        raise Rejected(f"{code} file={file} line={line}") from None


def sanitize(
    source: Path,
    limits: Limits = Limits(),
    *,
    before: date | None = None,
    adapter: str = "codex",
) -> list[Event]:
    return _read(source, limits, False, before, adapter)


def sample_groups(events: list[Event], count: int, seed: int = 17) -> list[Event]:
    """Select connected thread families, including shared missing ancestors."""
    parents: dict[int, int] = {}

    def find(i: int) -> int:
        parents.setdefault(i, i)
        while i != parents[i]:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    owners = {e.file: e.thread for e in events if e.kind == "meta"}

    def group(e: Event) -> int:
        return e.thread or (owners.get(e.file, 0) if e.kind == "secondary" else 0)

    for event in events:
        if not group(event):
            raise Rejected("missing_thread")
        root = find(group(event))
        if event.parent:
            parents[root] = find(event.parent)
    roots = sorted({find(t) for t in parents})
    if not 1 <= count <= len(roots):
        raise Rejected("invalid_group_count")
    chosen = set(Random(seed).sample(roots, count))
    return [e for e in events if find(group(e)) in chosen]


def verify(path: Path, limits: Limits = Limits()) -> list[Event]:
    return _read(path, limits, True)


def export(events: Iterable[Event], source: Path, target: Path) -> None:
    """Publish with an exclusive hard link only after validating the entire stream."""
    try:
        root = safe_path(source)
        output = safe_path(target)
        repo = Path(__file__).resolve().parents[1]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}\.events\.jsonl", target.name):
            raise Rejected("invalid_target_name")
        if root.is_file():
            root = root.parent
        if (
            output.is_relative_to(root)
            or output.is_relative_to(repo)
            or output.exists()
        ):
            raise Rejected("unsafe_destination")
        for directory in (output.parent, *output.parents):
            if (directory / ".git").exists() or (directory / "pyproject.toml").exists():
                raise Rejected("project_destination")
        if not output.parent.is_dir():
            raise Rejected("missing_destination")
        with tempfile.NamedTemporaryFile(
            "w", encoding="ascii", dir=output.parent, delete=False
        ) as stream:
            temp = Path(stream.name)
            try:
                count = 0
                for event in events:
                    row = asdict(event)
                    privacy_check(row)
                    stream.write(json.dumps(row, separators=(",", ":")) + "\n")
                    count += 1
                if count == 0:
                    raise Rejected("empty_export")
                stream.close()
                os.link(temp, output)
            finally:
                stream.close()
                temp.unlink(missing_ok=True)
    except Rejected:
        raise
    except Exception:
        raise Rejected("export_failed") from None

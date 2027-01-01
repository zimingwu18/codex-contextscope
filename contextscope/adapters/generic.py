"""Generic Coding Agent JSONL adapter with explicit partial capabilities."""
from __future__ import annotations

import hashlib
import os
from datetime import date
from pathlib import Path
from typing import Any

from ..privacy import Event, Rejected, TOOLS, _num, _size, _time, safe_path
from .base import Capabilities


class GenericJSONLAdapter:
    """Reference adapter for non-Codex agent logs without compaction or TTFT events.

    Expected line schema (each line is a JSON object with an ``event`` key):
    - ``{"event": "session", "session_id": "...", "parent_session_id": "..."}``
    - ``{"event": "usage", "response_id": "...", "session_id": "...", "turn_id": "...",
         "model": "...", "input_tokens": 1000, "cached_input_tokens": 800,
         "output_tokens": 50}``
    - ``{"event": "tool_call", "call_id": "...", "tool": "exec"}``
    - ``{"event": "tool_result", "call_id": "...", "output": "..." | [...]}``
    """

    name = "generic"
    capabilities = Capabilities(
        reliable_response_id=True,
        cache_usage=True,
        compaction_markers=False,
        task_timing=False,
        tool_payloads=True,
    )

    def __init__(self) -> None:
        self.ids: dict[tuple[str, str], int] = {}
        self._seen_images: set[bytes] = set()
        self.thread = 0
        self.turn = 0

    def reset_file(self) -> None:
        self.thread = 0
        self.turn = 0

    def discover(self, source: Path, before: date | None = None) -> list[Path]:
        if before is not None:
            raise Rejected("date_filter_unsupported")
        root = safe_path(source)
        if root.is_file():
            if root.name.endswith((".jsonl", ".jsonl.zst")) and not root.name.endswith(
                ".events.jsonl"
            ):
                return [root]
            raise Rejected("unsupported_source")
        if not root.is_dir():
            raise Rejected("missing_source")
        found: list[Path] = []
        for base, dirs, names in os.walk(root):
            for dirname in dirs:
                safe_path(Path(base) / dirname)
            for name in names:
                if name.endswith((".jsonl", ".jsonl.zst")) and not name.endswith(
                    ".events.jsonl"
                ):
                    found.append(safe_path(Path(base) / name))
        if not found:
            raise Rejected("no_traces")
        return sorted(found)

    def ref(self, domain: str, value: Any) -> int:
        if not value:
            return 0
        if not isinstance(value, str) or len(value) > 512:
            raise Rejected("invalid_id")
        return self.ids.setdefault((domain, value), len(self.ids) + 1)

    def _payload(self, o: Any) -> dict[str, int]:
        d = dict(
            text=0,
            images=0,
            audio=0,
            image_bytes=0,
            audio_bytes=0,
            dup_images=0,
            dup_image_bytes=0,
        )
        for item in o if isinstance(o, list) else [o]:
            if isinstance(item, str):
                d["text"] += _size(item)
            elif isinstance(item, dict):
                kind = item.get("type")
                if kind in ("image", "input_image"):
                    url = item.get("image_url") or item.get("data")
                    n = _size(url)
                    d["images"] += 1
                    d["image_bytes"] += n
                    if isinstance(url, str) and url:
                        digest = hashlib.sha256(url.encode("utf-8")).digest()
                        if digest in self._seen_images:
                            d["dup_images"] += 1
                            d["dup_image_bytes"] += n
                        else:
                            self._seen_images.add(digest)
                elif kind in ("audio", "input_audio"):
                    d["audio"] += 1
                    d["audio_bytes"] += _size(item.get("audio_url") or item.get("data"))
                else:
                    d["text"] += _size(item.get("text"))
        return d

    def project(
        self, row: dict[str, Any], file: int, line: int, size: int
    ) -> Event | None:
        ev = row.get("event")
        if not isinstance(ev, str):
            raise Rejected("invalid_event")
        if ev == "session":
            self.thread = self.ref("thread", row.get("session_id"))
            self.turn = 0
            return Event(
                "meta",
                file=file,
                line=line,
                thread=self.thread,
                turn=0,
                ms=_time(row.get("timestamp")),
                parent=self.ref("thread", row.get("parent_session_id")),
            )
        thread = self.ref("thread", row.get("session_id")) or self.thread
        turn = self.ref("turn", row.get("turn_id")) or self.turn
        ms = _time(row.get("timestamp"))
        if ev == "usage":
            inp = _num(row.get("input_tokens"))
            cached = _num(row.get("cached_input_tokens"))
            out = _num(row.get("output_tokens"))
            written = _num(row.get("cache_write_input_tokens"))
            invalid = any(
                src in row and row[src] is not None and _num(row[src]) is None
                for src in (
                    "input_tokens",
                    "cached_input_tokens",
                    "output_tokens",
                    "cache_write_input_tokens",
                )
            )
            return Event(
                "invalid" if invalid else "usage",
                file=file,
                line=line,
                thread=thread,
                turn=turn,
                ms=ms,
                response=self.ref("resp", row.get("response_id")),
                model=self.ref("model", row.get("model")),
                inp=inp,
                cached=cached,
                out=out,
                written=written,
            )
        if ev == "tool_call":
            name = row.get("tool")
            return Event(
                "call",
                file=file,
                line=line,
                thread=thread,
                turn=turn,
                ms=ms,
                call=self.ref("call", row.get("call_id")),
                tool=name if name in TOOLS else "other",
            )
        if ev == "tool_result":
            stats = self._payload(row.get("output"))
            return Event(
                "result",
                file=file,
                line=line,
                thread=thread,
                turn=turn,
                ms=ms,
                call=self.ref("call", row.get("call_id")),
                size=size,
                text=stats["text"],
                images=stats["images"],
                audio=stats["audio"],
                image_bytes=stats["image_bytes"],
                audio_bytes=stats["audio_bytes"],
                dup_images=stats["dup_images"],
                dup_image_bytes=stats["dup_image_bytes"],
            )
        return Event("unknown", file=file, line=line, thread=thread, turn=turn, ms=ms)

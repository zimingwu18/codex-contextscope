"""OpenAI Codex CLI / Desktop rollout adapter."""
from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Any

from ..privacy import Event, Rejected, TOOLS, _num, _size, _time, sources
from .base import Capabilities


class CodexAdapter:
    """Project Codex rollout JSONL/Zstandard records into anonymous Events.

    IDs and image digests live strictly in memory for a single batch and are
    never serialized.
    """

    name = "codex"
    capabilities = Capabilities(
        reliable_response_id=True,
        cache_usage=True,
        compaction_markers=True,
        task_timing=True,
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
        paths = sources(source)
        if before:
            selected = []
            for path in paths:
                match = re.match(r"rollout-(\d{4}-\d{2}-\d{2})T", path.name)
                if not match:
                    raise Rejected("unrecognized_rollout_date")
                if date.fromisoformat(match[1]) < before:
                    selected.append(path)
            paths = selected
        return paths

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
                if item.get("type") == "input_image":
                    url = item.get("image_url")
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
                elif item.get("type") == "input_audio":
                    d["audio"] += 1
                    d["audio_bytes"] += _size(item.get("audio_url"))
                else:
                    d["text"] += _size(item.get("text"))
        return d

    def project(
        self, row: dict[str, Any], file: int, line: int, size: int
    ) -> Event | None:
        k = row["type"]
        p = row["payload"]
        z = p.get("type")
        if k == "session_meta":
            self.thread = self.ref("thread", p.get("id"))
            self.turn = 0
        if k == "event_msg" and z == "task_started":
            self.turn = self.ref("turn", p.get("turn_id"))
        common: dict[str, Any] = dict(
            file=file,
            line=line,
            thread=self.thread,
            turn=self.turn,
            ms=_time(row.get("timestamp")),
        )

        def make(kind: str, **kw: Any) -> Event:
            fields: dict[str, Any] = {**common, **kw}
            return Event(kind, **fields)

        if k == "session_meta":
            base = p.get("history_base") or {}
            return make(
                "meta",
                parent=self.ref("thread", base.get("thread_id")),
                boundary=_num(base.get("end_ordinal_exclusive")),
            )
        if k == "compacted":
            latest = p.get("latest_token_usage_record") or {}
            return make(
                "compact",
                response=self.ref("resp", p.get("compaction_response_id")),
                snapshot=self.ref("resp", latest.get("response_id")),
            )
        if k == "token_usage_record" or (
            k == "event_msg" and z == "raw_response_completed"
        ):
            primary = k == "token_usage_record"
            u = p.get("usage" if primary else "token_usage") or {}
            model = p.get("model")
            nums = {
                dst: _num(u.get(src))
                for dst, src in [
                    ("inp", "input_tokens"),
                    ("cached", "cached_input_tokens"),
                    ("out", "output_tokens"),
                    ("written", "cache_write_input_tokens"),
                ]
            }
            invalid = any(
                src in u and u[src] is not None and _num(u[src]) is None
                for src in (
                    "input_tokens",
                    "cached_input_tokens",
                    "output_tokens",
                    "cache_write_input_tokens",
                )
            )
            return make(
                "invalid" if invalid else ("usage" if primary else "secondary"),
                response=self.ref("resp", p.get("response_id")),
                # A secondary event may be mirrored in an observer's rollout.
                # Only its explicit thread_id identifies the originating thread.
                thread=self.ref("thread", p.get("thread_id"))
                or (self.thread if primary else 0),
                turn=self.ref("turn", p.get("turn_id")) if primary else self.turn,
                model=self.ref("model", model),
                review=int(model == "codex-auto-review"),
                **nums,
            )
        if k == "event_msg" and z in ("task_started", "task_complete", "turn_aborted"):
            return make(
                {
                    "task_started": "start",
                    "task_complete": "end",
                    "turn_aborted": "abort",
                }[z],
                turn=self.ref("turn", p.get("turn_id")),
                ttft=_num(p.get("time_to_first_token_ms")),
                duration=_num(p.get("duration_ms")),
            )
        if k == "response_item" and z in (
            "function_call",
            "custom_tool_call",
            "function_call_output",
            "custom_tool_call_output",
        ):
            cid = self.ref("call", p.get("call_id"))
            if z.endswith("_output"):
                return make(
                    "result", call=cid, size=size, **self._payload(p.get("output"))
                )
            name = p.get("name")
            return make("call", call=cid, tool=name if name in TOOLS else "other")
        if k not in ("event_msg", "turn_context", "world_state", "response_item"):
            return make("unknown")
        return None

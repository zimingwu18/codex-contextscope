"""Local-only projection. Never expose source keys, free text, or exception details."""
from __future__ import annotations

import io
import os
import stat
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Iterator, cast

import zstandard as zstd


class Rejected(ValueError):
    """Only fixed error codes and numeric coordinates may reach the CLI."""


@dataclass(frozen=True, slots=True)
class Limits:
    line: int = 64 << 20
    file: int = 2 << 30
    events: int = 2_000_000

    def __post_init__(self) -> None:
        if min(self.line, self.file, self.events) < 1:
            raise Rejected("invalid_limits")


@dataclass(frozen=True, slots=True)
class Event:
    kind: str
    file: int
    line: int
    thread: int
    schema: int = 1
    ms: int | None = None
    turn: int = 0
    response: int = 0
    model: int = 0
    review: int = 0
    inp: int | None = None
    cached: int | None = None
    written: int | None = None
    out: int | None = None
    parent: int = 0
    boundary: int | None = None
    snapshot: int = 0
    ttft: int | None = None
    duration: int | None = None
    call: int = 0
    tool: str = "other"
    size: int = 0
    text: int = 0
    images: int = 0
    audio: int = 0
    image_bytes: int = 0
    audio_bytes: int = 0
    dup_images: int = 0
    dup_image_bytes: int = 0


KINDS = {
    "meta",
    "usage",
    "secondary",
    "compact",
    "start",
    "end",
    "abort",
    "call",
    "result",
    "invalid",
    "unknown",
}
TOOLS = {"exec", "wait", "js", "sleep", "other"}
NULLABLE = {"ms", "inp", "cached", "written", "out", "boundary", "ttft", "duration"}
KEYS = {f.name for f in fields(Event)}
MAX_INT = (1 << 53) - 1


def privacy_check(row: dict[str, Any]) -> Event:
    """Closed schema: no nested containers, arbitrary strings or bool-as-int."""
    if not isinstance(row, dict) or row.keys() != KEYS:
        raise Rejected("unsafe_schema")
    for key, value in row.items():
        if key in ("kind", "tool"):
            if type(value) is not str or value not in (
                KINDS if key == "kind" else TOOLS
            ):
                raise Rejected("unsafe_enum")
        elif value is None and key in NULLABLE:
            continue
        elif type(value) is not int or not (0 <= value <= MAX_INT):
            raise Rejected("unsafe_scalar")
    e = Event(**row)
    if (
        e.schema != 1
        or not e.file
        or not e.line
        or e.review > 1
        or e.dup_images > e.images
        or e.dup_image_bytes > e.image_bytes
    ):
        raise Rejected("unsafe_range")
    return e


def safe_path(path: Path) -> Path:
    """Check before resolving. A junction can conceal a path outside the tree."""
    if ".." in path.parts:
        raise Rejected("parent_traversal")
    path = path.absolute()
    for item in (*reversed(path.parents), path):
        try:
            st = item.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
            raise Rejected("link_or_reparse")
    return path.resolve()


def sources(source: Path) -> list[Path]:
    root = safe_path(source)
    if root.is_file():
        if root.name.endswith((".jsonl", ".jsonl.zst")) and not root.name.endswith(
            ".events.jsonl"
        ):
            return [root]
        raise Rejected("unsupported_source")
    if not root.is_dir():
        raise Rejected("missing_source")
    found = []
    for base, dirs, names in os.walk(root, onerror=_walk_error):
        for dirname in dirs:
            safe_path(Path(base) / dirname)
        for name in names:
            if name.startswith("rollout-") and name.endswith((".jsonl", ".jsonl.zst")):
                found += sources(Path(base) / name)
    if not found:
        raise Rejected("no_traces")
    return sorted(found)


def _walk_error(error: OSError) -> None:
    raise Rejected("unreadable_directory")


def _frames(stream: BinaryIO) -> None:
    # Some stream readers accept a truncated final frame. Verify block envelopes
    # without decoding or buffering the payload. The decoder checks checksums.
    end = stream.seek(0, 2)
    stream.seek(0)
    if end == 0:
        raise Rejected("empty_zstd")
    while stream.tell() < end:
        head = stream.read(5)
        if len(head) != 5 or head[:4] != b"\x28\xb5\x2f\xfd":
            raise Rejected("invalid_frame")
        stream.seek(zstd.frame_header_size(head) - 5, 1)
        while True:
            b = stream.read(3)
            if len(b) != 3:
                raise Rejected("short_block")
            header = int.from_bytes(b, "little")
            encoding = (header >> 1) & 3
            if encoding == 3:
                raise Rejected("invalid_block")
            stream.seek(1 if encoding == 1 else header >> 3, 1)
            if header & 1:
                break
        if head[4] & 4:
            stream.seek(4, 1)
        if stream.tell() > end:
            raise Rejected("short_frame")
    stream.seek(0)


def _lines(stream: BinaryIO, limits: Limits) -> Iterator[bytes]:
    total = 0
    while data := stream.readline(min(limits.line, limits.file - total) + 1):
        total += len(data)
        if len(data) > limits.line or total > limits.file:
            raise Rejected("input_limit")
        yield data


def lines(path: Path, limits: Limits) -> Iterator[bytes]:
    before = path.stat()
    if not stat.S_ISREG(before.st_mode):
        raise Rejected("not_regular")
    with path.open("rb") as stream:
        if path.suffix == ".zst":
            _frames(stream)
            with zstd.ZstdDecompressor(max_window_size=128 << 20).stream_reader(
                stream, read_across_frames=True
            ) as reader:
                with io.BufferedReader(cast(io.RawIOBase, reader)) as buffered:
                    yield from _lines(cast(BinaryIO, buffered), limits)
        else:
            yield from _lines(stream, limits)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ino) != (
        after.st_size,
        after.st_mtime_ns,
        after.st_ino,
    ):
        raise Rejected("source_changed")


def _num(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= MAX_INT else None


def _time(value: Any) -> int | None:
    if not isinstance(value, str):
        return None

    try:
        when = datetime.fromisoformat(value)
        if when.tzinfo is not None:
            return (
                (when - datetime(1970, 1, 1, tzinfo=timezone.utc))
                // datetime.resolution
                // 1000
            )
    except (ValueError, OverflowError):
        pass
    return None


def _size(value: Any) -> int:
    return len(value.encode("utf-8")) if isinstance(value, str) else 0


# Backward-compatible re-export; implementation lives in contextscope.adapters.codex.
from .adapters.codex import CodexAdapter as CodexAdapter  # noqa: E402

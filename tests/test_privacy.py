import json
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest
import zstandard as zstd

from contextscope.local import export, sanitize, verify
from contextscope.privacy import Event, Limits, Rejected, privacy_check


def raw() -> bytes:
    secret = r"C:\Users\PRIVATE\src.py /home/PRIVATE sk-fakePRIVATE def PRIVATE(): 对话"
    items: list[tuple[str, dict[str, Any]]] = [
        ("session_meta", dict(id=secret, cwd=secret)),
        (
            "response_item",
            dict(type="function_call", name=secret, arguments=secret, call_id=secret),
        ),
        (
            "response_item",
            dict(
                type="function_call_output",
                call_id=secret,
                output=[
                    dict(type="input_image", image_url="data:image/png;base64,PRIVATE"),
                    dict(type="input_audio", audio_url="data:audio/wav;base64,PRIVATE"),
                    dict(type="input_text", text=secret),
                ],
            ),
        ),
    ]
    return b"".join(
        (
            json.dumps(dict(timestamp="2026-12-01T01:00:00Z", type=k, payload=p)) + "\n"
        ).encode()
        for k, p in items
    )


def test_minimize_and_publish(tmp_path: Path) -> None:
    folder = tmp_path / "input"
    folder.mkdir()
    src = folder / "rollout-1.jsonl"
    src.write_bytes(raw())
    out = tmp_path / "safe.events.jsonl"
    data = sanitize(folder)
    export(data, folder, out)
    assert verify(out) == data
    assert data[-1].images == data[-1].audio == 1
    assert data[-1].size == len(raw().splitlines(keepends=True)[-1])
    assert data[1].call == data[2].call and data[1].tool == "other"
    for word in ("PRIVATE", "data:image", "Users", "2026", "对话", "src.py"):
        assert word not in out.read_text()
    with pytest.raises(Rejected):
        export(data, src, out)
    assert src.read_bytes() == raw()


@pytest.mark.parametrize(
    "bad",
    [
        {"kind": "PRIVATE"},
        {"thread": True},
        {"model": []},
        {"extra": 0},
        {"line": -1},
        {"tool": "PRIVATE"},
    ],
)
def test_closed_schema(bad: dict[str, Any]) -> None:
    with pytest.raises(Rejected):
        privacy_check(asdict(Event("meta", 1, 1, 1)) | bad)


def test_fail_closed(tmp_path: Path) -> None:
    folder = tmp_path / "raw"
    folder.mkdir()
    src = folder / "rollout-private.jsonl"
    src.write_bytes(raw())
    events = sanitize(src)
    with pytest.raises(Rejected):
        export(events, src, folder / "bad.events.jsonl")
    with pytest.raises(Rejected):
        export(
            [events[0], replace(events[1], tool="PRIVATE")],
            src,
            tmp_path / "ok.events.jsonl",
        )
    assert list(tmp_path.iterdir()) == [folder]
    for limits in (Limits(line=12), Limits(file=50), Limits(events=1)):
        with pytest.raises(Rejected, match="limit"):
            sanitize(src, limits)
    src.write_bytes(raw() + b'{"PRIVATE":"unfinished')
    with pytest.raises(Rejected) as err:
        sanitize(src)
    assert "PRIVATE" not in str(err.value) and str(tmp_path) not in str(err.value)


def test_zstd_frames(tmp_path: Path) -> None:
    src = tmp_path / "test.jsonl.zst"
    buf = zstd.ZstdCompressor(write_checksum=True).compress(raw())
    src.write_bytes(buf * 2)
    assert len(sanitize(src)) == 6
    src.write_bytes(buf[:-1])
    with pytest.raises(Rejected):
        sanitize(src)


def test_database_and_duplicate_keys(tmp_path: Path) -> None:
    db = tmp_path / "data.db"
    db.write_bytes(raw())
    with pytest.raises(Rejected):
        sanitize(db)
    out = tmp_path / "ambiguous.events.jsonl"
    out.write_bytes(b'{"kind":"x","kind":"y"}')
    with pytest.raises(Rejected, match="duplicate_key"):
        verify(out)

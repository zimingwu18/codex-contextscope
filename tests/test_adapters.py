"""Contract tests for TraceAdapter implementations and image dedup accounting."""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from contextscope.adapters import ADAPTERS, Capabilities, get_adapter
from contextscope.cli import main
from contextscope.local import export, sanitize, verify
from contextscope.observe import analyze
from contextscope.privacy import Event, Rejected, privacy_check


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_bytes(b"".join((json.dumps(r) + "\n").encode("utf-8") for r in rows))
    return path


def test_adapter_registry_and_unknown() -> None:
    assert {"codex", "generic"} <= set(ADAPTERS)
    for name in ADAPTERS:
        adapter = get_adapter(name)
        assert adapter.name == name
        assert isinstance(adapter.capabilities, Capabilities)
    with pytest.raises(Rejected, match="unknown_adapter"):
        get_adapter("nonexistent")


def test_generic_adapter_reports_unavailable_capabilities(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    img_a = "data:image/png;base64,AAAASECRET1111"
    img_b = "data:image/png;base64,BBBBSECRET2222"
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    src = _write_jsonl(
        raw_dir / "agent.jsonl",
        [
            {
                "event": "session",
                "timestamp": "2026-12-01T00:00:00Z",
                "session_id": "sess-secret",
            },
            {
                "event": "usage",
                "timestamp": "2026-12-01T00:00:01Z",
                "response_id": "r1",
                "turn_id": "t1",
                "model": "other-agent-model",
                "input_tokens": 1000,
                "cached_input_tokens": 700,
                "output_tokens": 40,
            },
            {
                "event": "tool_call",
                "timestamp": "2026-12-01T00:00:02Z",
                "call_id": "c1",
                "tool": "exec",
            },
            {
                "event": "tool_result",
                "timestamp": "2026-12-01T00:00:03Z",
                "call_id": "c1",
                "output": [
                    {"type": "image", "image_url": img_a},
                    {"type": "image", "image_url": img_a},
                    {"type": "image", "image_url": img_b},
                    {"type": "text", "text": "PRIVATE_TEXT"},
                ],
            },
        ],
    )
    assert main(["analyze", "--adapter", "generic", "--input", str(src)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["capabilities"]["compaction_markers"] is False
    assert report["capabilities"]["task_timing"] is False
    assert report["compaction"] == {
        "status": "unavailable",
        "reason": "adapter_unsupported",
    }
    assert report["idle"] == {
        "status": "unavailable",
        "reason": "adapter_unsupported",
    }
    assert report["audit"]["union_input"] == 1000
    payload = report["payload"]
    assert payload["images"] == 3
    assert payload["dup_images"] == 1
    assert payload["dup_image_bytes"] == len(img_a.encode("utf-8"))
    assert payload["image_dedup_byte_fraction"] == pytest.approx(
        len(img_a) / (2 * len(img_a) + len(img_b))
    )

    out = tmp_path / "generic_safe.events.jsonl"
    events = sanitize(src, adapter="generic")
    export(events, src, out)
    assert verify(out) == events
    exported_text = out.read_text(encoding="ascii")
    for leak in ("SECRET", "PRIVATE_TEXT", "sess-secret", "other-agent-model"):
        assert leak not in exported_text


def test_codex_adapter_image_dedup_across_calls(tmp_path: Path) -> None:
    same_img = "data:image/png;base64,REPEATED_FRAME_DATA"
    diff_img = "data:image/png;base64,UNIQUE_FRAME_DATA"
    src = _write_jsonl(
        tmp_path / "rollout-2026-12-01T00-00-00.jsonl",
        [
            {
                "timestamp": "2026-12-01T00:00:00Z",
                "type": "session_meta",
                "payload": {"id": "t1"},
            },
            {
                "timestamp": "2026-12-01T00:00:01Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "c1",
                    "output": [
                        {"type": "input_image", "image_url": same_img},
                        {"type": "input_image", "image_url": diff_img},
                    ],
                },
            },
            {
                "timestamp": "2026-12-01T00:00:02Z",
                "type": "response_item",
                "payload": {
                    "type": "function_call_output",
                    "call_id": "c2",
                    "output": [{"type": "input_image", "image_url": same_img}],
                },
            },
        ],
    )
    report = analyze(sanitize(src, adapter="codex"))
    p = report["payload"]
    assert p["images"] == 3
    assert p["dup_images"] == 1
    assert p["dup_image_bytes"] == len(same_img)
    assert p["image_dedup_byte_fraction"] == pytest.approx(
        len(same_img) / (2 * len(same_img) + len(diff_img))
    )


def test_generic_adapter_rejects_date_filter(tmp_path: Path) -> None:
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    src = _write_jsonl(
        raw_dir / "agent.jsonl",
        [{"event": "session", "session_id": "s1"}],
    )
    with pytest.raises(Rejected, match="date_filter_unsupported"):
        sanitize(src, before=date(2026, 12, 2), adapter="generic")


@pytest.mark.parametrize(
    "bad",
    [
        {"images": 1, "dup_images": 2},
        {"image_bytes": 10, "dup_image_bytes": 20},
    ],
)
def test_privacy_check_rejects_invalid_dedup_bounds(bad: dict[str, int]) -> None:
    with pytest.raises(Rejected, match="unsafe_range"):
        privacy_check(asdict(Event("result", 1, 1, 1)) | bad)

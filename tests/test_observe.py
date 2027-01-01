from __future__ import annotations
import json
from pathlib import Path
from dataclasses import replace
import pytest
from contextscope.privacy import Event
from contextscope.local import sanitize
from contextscope.cli import main
from contextscope.observe import analyze

SAMPLE = Path(__file__).resolve().parents[1] / "benchmarks/expected/synthetic.jsonl"


def test_cli(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["analyze", "--input", str(SAMPLE)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["audit"]["counts"]["overlap"] == 1
    assert result["audit"]["roles"] == {"ordinary": 6, "review": 1, "compact": 1}
    assert result["audit"]["union_input"] == 5080
    curve = result["compaction"]["complete"]
    assert [v["uncached_sum"] for v in curve.values()] == [100, 50, 200, 80, 70, 50]
    assert result["compaction"]["uncached_change"]["median"] == 100
    assert result["idle"]["all"]["ge_30m"]["ttft_ms_median"] == 500
    assert result["payload"]["media_rows"] == 1


def test_cli_hides_path(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["analyze", "--input", "PRIVATE.db"]) == 2
    assert "PRIVATE" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "mutation", ["model", "missing", "turn", "barrier", "invalid", "duplicate_marker"]
)
def test_no_spurious_windows(mutation: str) -> None:
    rows = sanitize(SAMPLE)
    idx = next(i for i, r in enumerate(rows) if r.kind == "compact")
    r = rows[idx + 1]
    if mutation == "missing":
        rows[idx] = replace(rows[idx], response=0)
    if mutation == "model":
        rows[idx + 1] = replace(r, model=0)
    if mutation == "turn":
        rows[idx + 1] = replace(r, turn=999)
    if mutation == "barrier":
        rows[idx + 1] = replace(r, kind="invalid")
    if mutation == "invalid":
        rows[idx + 1] = replace(r, cached=10000)
    if mutation == "duplicate_marker":
        rows.append(replace(rows[idx], line=100))
    res = analyze(rows)
    assert not res["compaction"]["curve"]["P"]["n"]


def test_conflicting_and_inherited_usage() -> None:
    a = Event("usage", 1, 1, 4, model=1, turn=1, response=1, inp=4, cached=1)
    b = replace(a, file=2)
    meta = Event("meta", 2, 2, 5, parent=7)
    assert analyze([a, b, meta])["audit"]["counts"]["missing_parents"] == 1
    assert analyze([a, b])["audit"]["union_input"] == 4
    assert analyze([a, replace(b, inp=6)])["audit"]["counts"]["conflicts"] == 1
    assert (
        analyze([a, replace(b, kind="secondary", response=4)])["audit"]["union_input"]
        == 8
    )


def test_aborted_boundary() -> None:
    rows = sanitize(SAMPLE)
    out = analyze([replace(e, kind="abort") if e.kind == "end" else e for e in rows])
    assert out["idle"]["all"]["ge_30m"]["n"] == 0

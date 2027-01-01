from pathlib import Path
import pytest
from tools.check_release import FIXTURE, ROOT, issue
from benchmarks.performance import measure


@pytest.mark.parametrize(
    "payload",
    [
        b"sk-" + b"a" * 30,
        b"data:audio/wav;base64," + b"z" * 40,
        b"private.db\x00",
        b"/home" + b"/user",
        b"C:" + b"\\work",
    ],
)
def test_release_filter(payload: bytes) -> None:
    assert issue("docs/notes.md", payload)
    assert issue(FIXTURE, payload) == "fixture_changed"
    assert issue("private.events.jsonl", b"{}") == "not_allowlisted"


def test_fixture_and_perf() -> None:
    p = ROOT / FIXTURE
    assert issue(FIXTURE, p.read_bytes()) is None
    assert measure(p)["source_bytes"] == p.stat().st_size

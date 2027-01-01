from datetime import date
from pathlib import Path
import pytest
from contextscope.local import sample_groups, sanitize, verify
from contextscope.privacy import Event, Limits, Rejected, lines
from contextscope.cli import main


def test_date_excludes_unfinished_rollout(tmp_path: Path) -> None:
    raw = b'{"type":"session_meta","payload":{"id":"x"}}\n'
    (tmp_path / "rollout-2025-01-01T00.jsonl").write_bytes(raw)
    (tmp_path / "rollout-2025-01-02T01.jsonl").write_bytes(b"incomplete")
    assert len(sanitize(tmp_path, before=date(2025, 1, 2))) == 1
    assert (
        main(
            [
                "analyze",
                "--input",
                str(tmp_path),
                "--before",
                "2025-01-02",
                "--sample-groups",
                "1",
            ]
        )
        == 0
    )
    with pytest.raises(Rejected):
        sanitize(tmp_path)


def test_preserve_related_threads() -> None:
    events = [
        Event("meta", 1, 1, 10, parent=99),
        Event("meta", 2, 1, 11, parent=99),
        Event("meta", 3, 1, 12, parent=11),
        Event("meta", 4, 1, 13),
    ]
    for seed in range(5):
        chosen = sample_groups(events, 1, seed)
        assert chosen in (events[:3], events[3:])
        assert chosen == sample_groups(events, 1, seed)
    with pytest.raises(Rejected):
        sample_groups(events, 3)


def test_change_detected(tmp_path: Path) -> None:
    f = tmp_path / "input.jsonl"
    f.write_bytes(b"one\n")
    it = lines(f, Limits())
    assert next(it) == b"one\n"
    with f.open("ab") as stream:
        stream.write(b"two\n")
    with pytest.raises(Rejected, match="source_changed"):
        list(it)


def test_projections_refuse_db(tmp_path: Path) -> None:
    with pytest.raises(Rejected, match="unsupported_projection"):
        verify(tmp_path / "never.db")


def test_block_symlink(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source.jsonl"
    source.touch()
    link = tmp_path / "alias.jsonl"
    try:
        link.symlink_to(source)
    except OSError:
        # On Windows without symlink privileges, exercise the junction bit
        # from lstat, with no need to elevate the test process.
        from unittest.mock import Mock

        original = Path.lstat

        def reparse(path: Path) -> object:
            if path == link:
                return Mock(st_mode=source.stat().st_mode, st_file_attributes=0x400)
            return original(path)

        monkeypatch.setattr(Path, "lstat", reparse)
    with pytest.raises(Rejected, match="link_or_reparse"):
        sanitize(link)

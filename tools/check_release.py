"""Scan publishable worktree files or the exact Git index. Never echo matches."""
from __future__ import annotations
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
from typing import Iterator

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = "benchmarks/expected/synthetic.jsonl"
DIGEST = "30f9d4ca80c53c0a9afa2f5b051c1e93e54e9adc99b2c0ba27b66536ec7689aa"
PATTERNS = {
    "home": r"(?i)(?:[A-Z]:[\\/]+(?:Users|Documents and Settings)[\\/]+|/(?:home|Users)/)[^/\s\\]+",
    "drive": r"(?i)\b[a-z]:[\\/](?![\\/])",
    "credential": r"(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)",
    "embedded_media": r"data:(?:image|audio)/[^\s,]+;base64,[A-Za-z0-9+/]{20,}",
    "identifier": r"(?i)\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b",
    "trace": r'(?m)^\s*\{.*"type"\s*:\s*"(?:session_meta|token_usage_record|response_item)"',
}


def issue(name: str, data: bytes) -> str | None:
    if name == FIXTURE:
        return (
            None
            if hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() == DIGEST
            else "fixture_changed"
        )
    if name not in (
        ".gitignore",
        ".gitattributes",
        "pyproject.toml",
        "LICENSE",
        "README.md",
        "README.zh-CN.md",
    ) and not re.fullmatch(
        r"(?:contextscope|benchmarks|tests|docs|tools)/[A-Za-z0-9_./-]+\.(?:py|md)"
        r"|benchmarks/scenarios/default\.json"
        r"|\.github/workflows/[A-Za-z0-9_.-]+\.yml",
        name,
    ):
        return "not_allowlisted"
    if len(data) > 2**20 or b"\0" in data:
        return "binary_or_large"
    text = data.decode("utf-8")
    if name == "tests/test_privacy.py":
        # Exact fictional strings used to exercise the privacy filter.
        text = text.replace("C:" + r"\Users\PRIVATE\src.py", "").replace(
            "/home" + "/PRIVATE", ""
        )
    return next(
        (key for key, pattern in PATTERNS.items() if re.search(pattern, text)), None
    )


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=ROOT, stderr=subprocess.DEVNULL)


def files(staged: bool) -> Iterator[tuple[str, bytes]]:
    args = ["--cached"] if staged else ["--cached", "--others", "--exclude-standard"]
    for name in git("ls-files", "-z", *args).decode().split("\0"):
        if not name:
            continue
        if staged:
            if git("ls-files", "--stage", "--", name).startswith(
                (b"120000", b"160000")
            ):
                raise ValueError("unsafe entry")
            yield name, git("show", ":" + name)
        else:
            path = ROOT / name
            if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
                raise ValueError("unsafe entry")
            yield name, path.read_bytes()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--staged", action="store_true")
    count = 0
    try:
        for count, (name, data) in enumerate(files(parser.parse_args().staged), 1):
            problem = issue(name, data)
            if problem:
                print(f"blocked file={count} rule={problem}")
                return 1
    except Exception:
        print("blocked: unable to inspect release files")
        return 1
    print(f"release files checked: {count}")
    return int(count == 0)


if __name__ == "__main__":
    raise SystemExit(main())

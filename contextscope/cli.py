"""JSON on stdout, sanitized error codes on stderr."""
from __future__ import annotations
import argparse
import json
from datetime import date
from pathlib import Path
import sys
from typing import Any, NoReturn
from .adapters import ADAPTERS, get_adapter
from .local import export, sanitize, verify, sample_groups
from .observe import analyze
from .privacy import Limits, Rejected


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.exit(2, "invalid arguments (see --help)\n")


def main(argv: list[str] | None = None) -> int:
    parser = Parser(
        prog="contextscope",
        description="Read local Coding Agent traces (Codex by default) without modifying them.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("analyze", "sanitize", "privacy-check"):
        sub = commands.add_parser(name)
        sub.add_argument("--input", type=Path, required=True)
        sub.add_argument("--line-mib", type=int, default=64)
        sub.add_argument("--file-mib", type=int, default=2048)
        if name != "privacy-check":
            sub.add_argument(
                "--adapter",
                choices=sorted(ADAPTERS),
                default="codex",
                help="Trace format adapter (default: codex)",
            )
            sub.add_argument(
                "--before",
                type=date.fromisoformat,
                help="Exclusive rollout filename date YYYY-MM-DD",
            )
            sub.add_argument(
                "--sample-groups",
                type=int,
                help="Sample entire connected thread families",
            )
            sub.add_argument("--seed", type=int, default=17)
        if name == "sanitize":
            sub.add_argument(
                "--output",
                type=Path,
                required=True,
                help="New *.events.jsonl outside source and project trees",
            )
        if name == "analyze":
            sub.add_argument(
                "--projected",
                action="store_true",
                help="Verify an existing anonymous event file",
            )
    args = parser.parse_args(argv)
    try:
        limits = Limits(args.line_mib << 20, args.file_mib << 20)
        projected = args.command == "privacy-check" or getattr(args, "projected", False)
        if projected and getattr(args, "before", None):
            raise Rejected("date_requires_raw_filenames")
        adapter_name = getattr(args, "adapter", "codex")
        events = (
            verify(args.input, limits)
            if projected
            else sanitize(args.input, limits, before=args.before, adapter=adapter_name)
        )
        if getattr(args, "sample_groups", None) is not None:
            events = sample_groups(events, args.sample_groups, args.seed)
        report: dict[str, Any] = {"schema": 1, "events": len(events), "status": "ok"}
        if args.command == "analyze":
            caps = None if projected else get_adapter(adapter_name).capabilities
            report = analyze(events, capabilities=caps)
        elif args.command == "sanitize":
            export(events, args.input, args.output)
        print(json.dumps(report, indent=2, allow_nan=False))
        return 0
    except Rejected as exc:
        print(str(exc), file=sys.stderr)
    except Exception:
        print("operation_failed", file=sys.stderr)
    return 2

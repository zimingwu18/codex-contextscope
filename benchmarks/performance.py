"""Optional local parser performance. Emits no paths or environment IDs."""
from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
from statistics import median
from time import perf_counter
import tracemalloc

from contextscope.local import sanitize, selected_sources
from contextscope.observe import analyze
from contextscope.privacy import Rejected
from .generate import ROOT


def measure(source: Path, before: date | None = None) -> dict[str, object]:
    size = sum(f.stat().st_size for f in selected_sources(source, before))
    expected = analyze(sanitize(source, before=before))
    times = []
    for _ in range(5):
        start = perf_counter()
        actual = analyze(sanitize(source, before=before))
        times.append(perf_counter() - start)
        if actual != expected:
            raise Rejected("unstable_sample")
    # Instrumentation changes timings. Allocate a separate pass for memory.
    tracemalloc.start()
    try:
        analyze(sanitize(source, before=before))
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return dict(
        source_bytes=size,
        seconds=times,
        median_seconds=median(times),
        source_bytes_per_second=size / median(times),
        peak_python_bytes=peak,
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path)
    parser.add_argument("--before", type=date.fromisoformat)
    args = parser.parse_args()
    try:
        result = measure(args.input or ROOT / "expected/synthetic.jsonl", args.before)
        result["evidence"] = "observed" if args.input else "synthetic_measured"
        print(json.dumps(result))
    except Exception:
        print("measurement failed")
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

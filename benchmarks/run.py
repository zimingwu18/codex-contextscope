"""Reproducible synthetic benchmarks. Never opens user traces."""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path
from random import Random
from statistics import median
from typing import Any, Iterator

from contextscope import __version__
from contextscope.local import sanitize
from contextscope.observe import analyze, ratio
from contextscope.sim import Config, POLICIES, Run, break_even, replay
from .generate import ROOT, SPEC, generate


def variations(full: bool) -> dict[str, Config]:
    c = Config()
    matrix = {"default": c}
    if full:
        matrix.update({f"read_{r}": replace(c, read=r) for r in (0, 0.5, 1)})
        matrix.update(
            {
                name: replace(c, ttl=t, predicted_ttl=t)
                for name, t in (
                    ("always", None),
                    ("never", 0),
                    ("5min", 300),
                    ("60min", 3600),
                )
            }
        )
        matrix.update(
            mispredict=replace(c, predicted_ttl=300),
            no_cache_value=replace(c, value_cache=False),
            ignore_gap=replace(c, ignore_gap=True),
            no_local=replace(c, local=False),
            no_fetch=replace(c, fetch=False),
            shared_summary=replace(c, shared=True),
            one_step=replace(c, horizon=1),
        )
    return matrix


def summarize(run: Run) -> dict[str, Any]:
    charges = [v for r in run.records for v in r.charges] + list(run.partial)
    inputs = sum(q.inp for q in charges)
    hits = sum(q.cached for q in charges)
    required = sum(r.needed for r in run.records)
    if not all(0 <= q.cached <= q.prefix <= q.inp and q.cost >= 0 for q in charges):
        raise AssertionError("invalid cache accounting")
    return dict(
        completed=len(run.records),
        failure=run.failure,
        complete_evidence=run.complete,
        cost=round(run.cost, 6),
        input=inputs,
        uncached=inputs - hits,
        cached_fraction=ratio(hits, inputs),
        prefix_fraction=ratio(sum(q.prefix for q in charges), inputs),
        peak=max((q.inp for q in charges), default=0),
        summary_calls=sum(q.purpose == "summary" for q in charges),
        fetch_calls=sum(q.purpose == "fetch" for q in charges),
        cost_by_purpose={
            p: round(sum(q.cost for q in charges if q.purpose == p), 6)
            for p in ("summary", "ordinary", "fetch")
        },
        payload_bytes=sum(r.payload for r in run.records),
        first_recall=ratio(sum(r.first for r in run.records), required),
        recall=ratio(sum(r.found for r in run.records), required),
        query_success=ratio(
            sum(r.found == r.needed for r in run.records), len(run.records)
        ),
    )


def compare(f: Run, s: Run) -> dict[str, float | None]:
    eligible = (
        f.complete
        and s.complete
        and len(f.records) == len(s.records)
        and bool(f.records)
    )
    diff = s.cost - f.cost if eligible else None
    return dict(
        delta=round(diff, 6) if diff is not None else None,
        relative=diff / f.cost if diff is not None and f.cost else None,
    )


def cases(full: bool, details: bool = False) -> Iterator[dict[str, Any]]:
    seeds = range(SPEC["full_seeds"]) if full else [SPEC["quick_seed"]]
    for variant, c in variations(full).items():
        for name, spec in SPEC["scenarios"].items():
            # Do not give short workloads extra weight through duplicate prefixes.
            lengths = (
                sorted({min(n, spec["limit"]) for n in SPEC["lengths"]})
                if full
                else [min(16, spec["limit"])]
            )
            for seed in seeds:
                for n in lengths:
                    work = generate(name, seed, n)
                    runs = {p: replay(work, c, p) for p in POLICIES}
                    row = dict(
                        variant=variant,
                        scenario=name,
                        seed=seed,
                        n=n,
                        strategies={p: summarize(r) for p, r in runs.items()},
                        paired=compare(runs["F"], runs["S"]),
                        payback=break_even(runs["K"], replay(work, c, "M")),
                    )
                    if details:
                        row["steps"] = {p: asdict(r) for p, r in runs.items()}
                    yield row


def interval(values: list[float]) -> dict[str, Any]:
    if not values:
        return dict(median=None, ci95=None)
    if len(values) < 10:
        return dict(
            median=median(values),
            ci95=None,
            directions=[(v > 0) - (v < 0) for v in values],
            leave_one_out=[
                median(values[:i] + values[i + 1 :]) for i in range(len(values))
            ]
            if len(values) > 1
            else [],
        )
    rng = Random(17)
    medians = sorted(median(rng.choices(values, k=len(values))) for _ in range(2000))
    return dict(median=median(values), ci95=[medians[49], medians[1949]])


def aggregate(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault((row["variant"], row["scenario"], row["n"]), []).append(row)
    result = []
    for (variant, name, n), items in groups.items():
        diffs = [
            r["paired"]["relative"]
            for r in items
            if r["paired"]["relative"] is not None
        ]
        result.append(
            dict(
                variant=variant,
                scenario=name,
                n=n,
                seeds=len(items),
                eligible=len(diffs),
                coverage=len(diffs) / len(items),
                relative=interval(diffs),
                policies={
                    p: dict(
                        feasible=sum(
                            r["strategies"][p]["failure"] is None for r in items
                        )
                        / len(items),
                        complete=sum(
                            r["strategies"][p]["complete_evidence"] for r in items
                        )
                        / len(items),
                    )
                    for p in POLICIES
                },
            )
        )
    return result


def fixture_check() -> dict[str, Any]:
    report = analyze(sanitize(ROOT / "expected/synthetic.jsonl"))
    curve = report["compaction"]["curve"]
    if [curve[k]["uncached_sum"] for k in ("P", "M", "R1")] != [100, 50, 200] or report[
        "audit"
    ]["union_input"] != 5080:
        raise AssertionError("synthetic accounting mismatch")
    return dict(evidence="synthetic_measured", fixture="synthetic.jsonl", status="ok")


def build(full: bool, details: bool = False) -> dict[str, Any]:
    fixture = fixture_check()
    rows = list(cases(full, details))
    return dict(
        version=__version__,
        spec=SPEC,
        evidence="simulated",
        fixture=fixture,
        suite="full" if full else "quick",
        configs={k: asdict(c) for k, c in variations(full).items()},
        summary=aggregate(rows),
        cases=rows,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=["quick", "full"], default="quick")
    parser.add_argument("--output", type=Path, help="New directory for report.json")
    parser.add_argument(
        "--details",
        action="store_true",
        help="Include action traces (large for full suite)",
    )
    args = parser.parse_args()
    if args.output and args.output.exists():
        parser.error("choose a new output directory")
    report = build(args.suite == "full", args.details)
    print(
        "SIMULATED   variant  scenario  steps  paired/seeds   median (S-F)/F",
        file=sys.stderr,
    )
    for row in report["summary"]:
        if row["variant"] != "default":
            continue
        value = row["relative"]["median"]
        fmt = f"{value:+.2%}" if value is not None else "n/a"
        print(
            f"            default  {row['scenario']:<9} {row['n']:>4}   {row['eligible']}/{row['seeds']}             {fmt}",
            file=sys.stderr,
        )
    if args.output:
        args.output.mkdir(parents=True, exist_ok=False)
        with (args.output / "report.json").open("x", encoding="utf-8") as out:
            json.dump(report, out, allow_nan=False)
    else:
        json.dump(report, sys.stdout, allow_nan=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

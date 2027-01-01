"""Isolate the effect of the lookahead fallback using disjoint seed ranges."""
from __future__ import annotations

from dataclasses import asdict, replace
import json
from statistics import median
from typing import Any
from .generate import SPEC, generate
from .run import summarize, interval
from contextscope import __version__
from contextscope.sim import Config, replay


def experiment(name: str, n: int, seeds: range) -> dict[str, Any]:
    baseline = Config()
    variant = replace(baseline, forecast_at_capacity=True)
    trials: list[dict[str, Any]] = []
    for seed in seeds:
        w = generate(name, seed, n)
        arms = {
            "F": replay(w, baseline, "F"),
            "S": replay(w, baseline, "S"),
            "D": replay(w, variant, "S"),
        }
        eligible = all(r.complete for r in arms.values())
        trials.append(
            dict(
                seed=seed,
                eligible=eligible,
                arms={k: summarize(r) for k, r in arms.items()},
                compact_at={
                    k: [
                        i for i, r in enumerate(run.records, 1) if "compact" in r.action
                    ]
                    for k, run in arms.items()
                },
            )
        )
    matched = [t["arms"] for t in trials if t["eligible"]]
    comparisons = {
        f"{p}_vs_{q}": interval(
            [(a[p]["cost"] - a[q]["cost"]) / a[q]["cost"] for a in matched]
        )
        for p, q in [("S", "F"), ("D", "F"), ("D", "S")]
    }
    coverage = {
        p: sum(t["arms"][p]["complete_evidence"] for t in trials)
        for p in ("F", "S", "D")
    }
    summaries = {
        p: median(a[p]["summary_calls"] for a in matched) if matched else None
        for p in coverage
    }
    return dict(
        scenario=name,
        n=n,
        count=len(trials),
        eligible=len(matched),
        complete=coverage,
        median_summaries=summaries,
        comparisons=comparisons,
        trials=trials,
    )


def main() -> None:
    report: dict[str, Any] = dict(
        version=__version__,
        evidence="simulated",
        spec=SPEC,
        config=asdict(Config()),
        changed_in_D={"forecast_at_capacity": True},
    )
    for cohort, seeds in [("original", range(30)), ("holdout", range(30, 60))]:
        report[cohort] = [
            experiment(name, n, seeds)
            for name, spec in SPEC["scenarios"].items()
            for n in SPEC["lengths"]
            if n <= spec["limit"]
        ]
    print(json.dumps(report, allow_nan=False))


if __name__ == "__main__":
    main()

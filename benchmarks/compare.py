"""Derive paired policy and ablation comparisons from the full simulated suite."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median
from typing import Any
from .run import interval

Row = dict[str, Any]


def paired(left: list[Row], right: list[Row]) -> Row:
    """Each row is one policy on the same scenario, horizon and seed."""
    valid = [
        (a, b)
        for a, b in zip(left, right, strict=True)
        if a["complete_evidence"]
        and b["complete_evidence"]
        and a["completed"] == b["completed"]
    ]
    out: Row = {"eligible": len(valid), "total": len(left)}
    for metric in ("cost", "payload_bytes", "uncached"):
        values = [(a[metric] - b[metric]) / b[metric] for a, b in valid if b[metric]]
        out[metric] = (
            interval(values) if metric == "cost" else median(values) if values else None
        )
    return out


def derive(report: Row) -> list[Row]:
    if report["evidence"] != "simulated" or report["suite"] != "full":
        raise ValueError("requires a full simulated suite")
    groups: dict[tuple[str, int], dict[str, dict[int, Row]]] = {}
    for r in report["cases"]:
        variants = groups.setdefault((r["scenario"], r["n"]), {})
        seeds = variants.setdefault(r["variant"], {})
        if r["seed"] in seeds:
            raise ValueError("duplicate seed")
        seeds[r["seed"]] = r
    rows = []
    for (name, n), variants in groups.items():
        base = variants["default"]
        if set(variants) != set(report["configs"]) or any(
            v.keys() != base.keys() for v in variants.values()
        ):
            raise ValueError("unpaired configuration")

        def runs(arm: str, variant: str = "default") -> list[Row]:
            return [variants[variant][seed]["strategies"][arm] for seed in sorted(base)]

        pay = [row["payback"] for row in base.values()]
        # Require all three arms to meet the evidence constraint when comparing
        # an ablation to default S on the primary comparison's eligible set.
        keep = [i for i, r in enumerate(runs("F")) if r["complete_evidence"]]
        ablations = {}
        for key in variants:
            if key == "default":
                continue
            arm = runs("S", key)
            default = runs("S")
            ablations[key] = paired([arm[i] for i in keep], [default[i] for i in keep])
        rows.append(
            dict(
                scenario=name,
                n=n,
                seed_count=len(base),
                payback=Counter(x["status"] for x in pay),
                first=Counter(str(x["first"]) for x in pay),
                persistent=Counter(str(x["persistent"]) for x in pay),
                vs_fixed=paired(runs("S"), runs("F")),
                vs_pi_style=paired(runs("S"), runs("P")),
                ablation_vs_default=ablations,
                policy={
                    p: dict(
                        complete=sum(a["complete_evidence"] for a in runs(p)),
                        feasible=sum(a["failure"] is None for a in runs(p)),
                        medians={
                            metric: median(values)
                            if (
                                values := [
                                    a[metric]
                                    for a in runs(p)
                                    if a["failure"] is None and a[metric] is not None
                                ]
                            )
                            else None
                            for metric in (
                                "cost",
                                "uncached",
                                "payload_bytes",
                                "first_recall",
                                "recall",
                                "summary_calls",
                                "fetch_calls",
                                "cached_fraction",
                            )
                        },
                    )
                    for p in ("K", "F", "P", "B", "S")
                },
            )
        )
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    report = json.loads(args.report.read_text(encoding="utf-8"))
    print(
        json.dumps(dict(evidence="simulated", groups=derive(report)), allow_nan=False)
    )


if __name__ == "__main__":
    main()

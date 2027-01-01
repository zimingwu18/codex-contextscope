"""Use independent RNG streams for size, tokens and evidence lookbacks."""
from __future__ import annotations
from pathlib import Path
import json
from random import Random
from typing import Any
from contextscope.sim import Block, Step, Workload

ROOT = Path(__file__).resolve().parent
SPEC: dict[str, Any] = json.loads((ROOT / "scenarios/default.json").read_text("utf-8"))


def generate(name: str, seed: int, n: int) -> Workload:
    spec = SPEC["scenarios"][name]
    volume = Random(seed + 1000)
    tokens = Random(seed + 2000)
    access = Random(seed + 3000)
    gaps = Random(seed + 4000)
    remaining = spec["initial"] - 4096
    history = [Block(-1, 4096, pinned=True)]
    while remaining:
        size = min(remaining, 4096)
        history.append(Block(-len(history) - 1, size))
        remaining -= size
    steps = []
    truth = []
    for i in range(1, min(n, spec["limit"]) + 1):
        value = tokens.randint(spec["min_tokens"], spec["max_tokens"])
        size = (
            volume.randint(300000, 6000000)
            if name == "media"
            else volume.randint(120, 40000)
        )
        gap = (
            gaps.choice([600, 1800, 3600, 7200])
            if name == "resume" and i % 4 == 1
            else gaps.randint(1, 15)
        )
        # Old evidence may be needed much later. No policy sees its next use.
        query = (
            i
            if i == 1 or access.random() < (0.22 if name == "media" else 0.65)
            else access.randint(1, i - 1)
        )
        steps.append(
            Step(Block(100000 + i, 96), Block(i, value, size, (i,)), gap, (query,))
        )
        truth.append(frozenset([query]))
    return Workload(tuple(history), tuple(steps), tuple(truth))

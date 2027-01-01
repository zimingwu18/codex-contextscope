from dataclasses import replace
from typing import Any
import pytest
from contextscope.sim import (
    Block,
    Config,
    POLICIES,
    Step,
    Workload,
    charge,
    compact,
    Run,
    Record,
    Charge,
    State,
    decide,
    replay,
    CapacityError,
    break_even,
    limit,
)
from benchmarks.generate import generate
from benchmarks.run import build, compare, interval, summarize, variations


def test_prefix_granularity_and_survival() -> None:
    c = Config()
    a = (Block(1, 150), Block(2, 80))
    b = a + (Block(3, 90),)
    q = charge(a, b, 1, 5, "ordinary", c)
    assert (q.inp, q.prefix, q.cached) == (320, 230, 128)
    assert q.cost == pytest.approx(192 + 12.8 + 15)
    assert charge(a, b, 1800, 5, "ordinary", c).cached == 0
    assert charge(a, b, 1800, 5, "ordinary", replace(c, ttl=None)).cached == 128
    assert charge(a, b, 0, 5, "ordinary", replace(c, ttl=0)).cached == 0
    assert (
        charge(a, (replace(a[0], version="edit"),) + a[1:], 0, 5, "ordinary", c).prefix
        == 0
    )


def test_compact_atomic_pins_and_evidence() -> None:
    c = Config(recent=1000, summary=128)
    hist = (
        Block(1, 512, pinned=True),
        Block(2, 512, facts=(8,)),
        Block(3, 700, facts=(9,)),
        Block(4, 1000, facts=(10,)),
    )
    new, size = compact(hist, c, 22)
    assert new[0] == hist[0] and new[-1] == hist[-1]
    assert size == 128 and new[1].facts == (9,)
    with pytest.raises(CapacityError):
        compact(hist[-1:], c, 1)


def test_immutable_pin_and_tie() -> None:
    user = Block(2, 10)
    tool = Block(3, 32, 1000000, pinned=True)
    c = Config(horizon=1)
    assert limit(tool, "clip", c) == tool
    # With no fetch penalty and equal token size the untouched action wins.
    choice = decide(
        State((), ()),
        user,
        replace(tool, pinned=False),
        0,
        [],
        replace(c, fetch_prior=0),
    )
    assert choice == "keep"


def test_reference_fetch_counted_and_evidence_gate() -> None:
    c = Config(horizon=1)
    tool = Block(10, 10000, 900000, (10,))
    work = Workload(
        (Block(1, 1000, pinned=True),),
        (Step(Block(2, 10), tool, 0, (10,)),),
        (frozenset([10]),),
    )
    normal = replay(work, c, "F")
    limited = replay(work, c, "S")
    denied = replay(work, replace(c, fetch=False), "S")
    clip = replay(work, c, "B")
    assert limited.records[0].action == "ref"
    assert [q.purpose for q in limited.records[0].charges] == ["ordinary", "fetch"]
    assert (
        limited.complete
        and limited.records[0].first == 0
        and limited.records[0].payload == 900064
    )
    assert not denied.complete and not clip.complete
    assert compare(normal, denied)["relative"] is None
    assert compare(normal, clip)["delta"] is None
    assert summarize(limited)["cost"] == pytest.approx(
        sum(x.cost for x in limited.records[0].charges)
    )


def test_policy_cannot_see_future_or_labels() -> None:
    w = generate("media", 17, 16)
    short = Workload(w.initial, w.steps[:1], (frozenset(),))
    assert (
        replay(short, Config(), "S").records[0].action
        == replay(w, Config(), "S").records[0].action
    )


def run_with_costs(*values: int) -> Run:
    return Run(
        tuple(
            Record("keep", (Charge("ordinary", v, 0, 0, 0, v),), 0, 0, 0, 0)
            for v in values
        )
    )


def test_payback_not_monotone() -> None:
    res = break_even(run_with_costs(5, 1, 7, 2), run_with_costs(3, 6, 1, 3))
    assert res["gains"] == [2, -3, 3, 2]
    assert res["first"] == 1 and res["persistent"] == 3
    assert break_even(run_with_costs(1), run_with_costs(2))["status"] == "censored"
    assert (
        break_even(Run((), "overflow"), run_with_costs(1))["status"] == "incomparable"
    )


def test_capacity_and_payback_stop() -> None:
    work = generate("long", 17, 64)
    keep = replay(work, Config(), "K")
    one = replay(work, Config(), "M")
    assert keep.failure and not keep.complete and compare(keep, one)["delta"] is None
    assert sum(ch.purpose == "summary" for r in one.records for ch in r.charges) == 1
    res = break_even(keep, one)
    assert res["common"] == min(len(keep.records), len(one.records))
    assert one.records[0].cost == sum(q.cost for q in one.records[0].charges)
    assert one.records[0].charges[0].purpose == "summary"


def test_summary_failure_accounting() -> None:
    w = Workload(
        (Block(0, 500, pinned=True), Block(1, 1000)),
        (Step(Block(2, 100), Block(3, 1200), 1, ()),),
        (frozenset(),),
    )
    c = Config(window=3000, reserve=1500, summary=128, recent=1000)
    trial = replay(w, c, "M")
    assert trial.failure == "ordinary_overflow" and trial.cost > 0
    assert trial.partial[0].purpose == "summary"
    assert replay(w, replace(c, summary=512), "M").failure == "summary_overflow"


@pytest.mark.parametrize(
    "cfg", [{"reserve": 0}, {"read": 1.5}, {"budget": 12}, {"grain": 0}, {"ttl": -3}]
)
def test_invalid_settings(cfg: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        Config(**cfg)


def test_benchmark_deterministic() -> None:
    assert build(False) == build(False)
    assert interval(list(map(float, range(12)))) == interval(
        list(map(float, range(12)))
    )
    assert interval([1.0])["ci95"] is None


@pytest.mark.parametrize("name", ["short", "media", "resume", "long"])
def test_ablation_matrix(name: str) -> None:
    w = generate(name, 2, 16)
    for c in variations(True).values():
        for policy in POLICIES:
            run = replay(w, c, policy)
            row = summarize(run)
            assert row["peak"] <= c.window
            assert row["uncached"] >= 0
            assert row["cost"] == pytest.approx(sum(row["cost_by_purpose"].values()))
            assert all(0 <= r.first <= r.found <= r.needed for r in run.records)

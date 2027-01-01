from dataclasses import replace
from contextscope.privacy import Event, CodexAdapter
from contextscope.ledger import Ledger
from contextscope.observe import analyze
from contextscope.local import sample_groups
from contextscope.sim import Config, replay, POLICIES
from benchmarks.forecast import experiment
from benchmarks.generate import generate


def test_mirror_thread_is_not_an_owner() -> None:
    adapter = CodexAdapter()
    adapter.thread = 999
    secondary = adapter.project(
        dict(
            type="event_msg",
            payload=dict(
                type="raw_response_completed",
                response_id="r",
                token_usage=dict(input_tokens=100, cached_input_tokens=80),
            ),
        ),
        1,
        2,
        200,
    )
    assert secondary is not None and not secondary.thread
    first = Event(
        "usage",
        2,
        3,
        300,
        turn=3,
        response=secondary.response,
        model=1,
        inp=100,
        cached=80,
    )
    items = [Event("meta", 1, 1, 999), secondary, Event("meta", 2, 1, 300), first]
    ledger = Ledger.reconcile(items)
    assert ledger.audit["counts"]["overlap"] == 1 and ledger.audit["union_input"] == 100
    assert len(sample_groups(items, 2)) == 4
    for wrong in [replace(secondary, thread=12), replace(secondary, cached=70)]:
        assert Ledger.reconcile([wrong, first]).audit["counts"]["conflicts"] == 1


def test_review_compaction_is_counted_once() -> None:
    report = analyze(
        [
            Event(
                "usage",
                1,
                1,
                1,
                turn=2,
                response=1,
                model=4,
                review=1,
                inp=100,
                cached=40,
            ),
            Event("compact", 1, 2, 1, response=1, snapshot=1),
        ]
    )
    assert report["audit"]["union_input"] == 100
    assert report["audit"]["roles"] == {"review_compact": 1}
    assert report["compaction"]["skipped"] == {"review_compaction": 1}


def test_forecast_only_changes_s_decisions() -> None:
    w = generate("long", 17, 16)
    cfg = Config()
    for p in POLICIES:
        if p == "S":
            continue
        assert replay(w, cfg, p) == replay(
            w, replace(cfg, forecast_at_capacity=True), p
        )
    row = experiment("long", 16, range(17, 18))
    assert row["trials"][0]["compact_at"]["S"] == [1, 9, 16]
    assert row["eligible"] <= min(row["complete"].values())

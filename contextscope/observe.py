"""Observational summaries, never counterfactual cost predictions."""
from __future__ import annotations
from collections import Counter, defaultdict
from math import ceil
from statistics import median
from typing import Any, Iterable, Sequence
from .adapters.base import Capabilities
from .ledger import Ledger, unc
from .privacy import Event


def ratio(a: int, b: int) -> float | None:
    return a / b if b else None


def mid(values: Iterable[int | float]) -> float | None:
    seq = list(values)
    return median(seq) if seq else None


def usage(rows: Sequence[Event]) -> dict[str, Any]:
    return dict(
        n=len(rows),
        input_median=mid(e.inp for e in rows if e.inp is not None),
        uncached_median=mid(map(unc, rows)),
        uncached_sum=sum(map(unc, rows)),
        cached_fraction_median=mid((e.cached or 0) / e.inp for e in rows if e.inp),
        cached_fraction_weighted=ratio(
            sum(e.cached or 0 for e in rows), sum(e.inp or 0 for e in rows)
        ),
    )


def _key(e: Event) -> tuple[int, int, int]:
    return e.thread, e.turn, e.model


def _delta(pairs: list[tuple[Event, Event]]) -> dict[str, Any]:
    grouped: dict[int, list[int]] = defaultdict(list)
    values = []
    for p, r in pairs:
        d = unc(r) - unc(p)
        values.append(d)
        grouped[p.thread].append(d)
    group_medians = [median(g) for g in grouped.values()]
    return dict(
        n=len(values),
        median=mid(values),
        total=sum(values),
        increases=sum(x > 0 for x in values),
        decreases=sum(x < 0 for x in values),
        threads=len(grouped),
        thread_median=mid(group_medians),
        thread_directions=[(x > 0) - (x < 0) for x in group_medians],
        leave_one_thread_out=[
            mid(d for i, g in enumerate(grouped.values()) if i != j for d in g)
            for j in range(len(grouped))
        ]
        if len(grouped) < 10
        else None,
    )


class WindowBuilder:
    @staticmethod
    def build(ledger: Ledger) -> dict[str, Any]:
        skipped: Counter[str] = Counter()
        windows: list[list[Event]] = []
        controls: dict[tuple[int, int, int], list[tuple[Event, Event]]] = defaultdict(
            list
        )

        def ordinary(e: Event) -> bool:
            return e.kind == "usage" and ledger.roles.get(e.response) == "ordinary"

        for rows in ledger.files.values():
            chain = [
                e
                for e in rows
                if e.kind
                in ("compact", "invalid", "start", "end", "abort", "meta", "unknown")
                or (e.kind == "usage" and ledger.roles.get(e.response) != "review")
            ]
            for i, e in enumerate(chain):
                if (
                    i
                    and ordinary(e)
                    and ordinary(chain[i - 1])
                    and _key(e) == _key(chain[i - 1])
                ):
                    controls[_key(e)].append((chain[i - 1], e))
                if e.kind != "compact":
                    continue
                if ledger.roles.get(e.response) == "review_compact":
                    skipped["review_compaction"] += 1
                    continue
                if not e.response:
                    skipped["missing_or_ambiguous_id"] += 1
                    continue
                if i < 2 or i + 1 >= len(chain):
                    skipped["boundary"] += 1
                    continue
                p, m, _, r = chain[i - 2 : i + 2]
                if (
                    m.kind != "usage"
                    or m.response != e.response
                    or ledger.roles.get(m.response) != "compact"
                ):
                    skipped["unmatched_call"] += 1
                    continue
                if not (
                    ordinary(p)
                    and ordinary(r)
                    and _key(p) == _key(m) == _key(r)
                    and e.thread == p.thread
                    and (not e.turn or e.turn == p.turn)
                ):
                    skipped["incompatible_neighbors"] += 1
                    continue
                window = [p, m, r]
                for later in chain[i + 2 : i + 5]:
                    if not ordinary(later) or _key(later) != _key(p):
                        break
                    window.append(later)
                windows.append(window)
        used = {e.response for w in windows for e in w}
        matched = []
        for w in windows:
            p = w[0]
            possible = [
                (a, b)
                for a, b in controls[_key(p)]
                if a.file == p.file
                and not {a.response, b.response} & used
                and abs((a.inp or 0) - (p.inp or 0)) <= 0.1 * (p.inp or 0)
            ]
            if possible:
                match = min(possible, key=lambda ab: abs(ab[0].line - p.line))
                used.update(e.response for e in match)
                matched.append(match)

        def curve(ws: list[list[Event]]) -> dict[str, Any]:
            return {
                k: usage([w[j] for w in ws if j < len(w)])
                for j, k in enumerate(("P", "M", "R1", "R2", "R3", "R4"))
            }

        return dict(
            skipped=dict(skipped),
            curve=curve(windows),
            complete=curve([w for w in windows if len(w) == 6]),
            uncached_change=_delta([(w[0], w[2]) for w in windows]),
            negative_control=_delta(matched),
            matched_fraction=ratio(len(matched), len(windows)),
        )


def idle_report(ledger: Ledger) -> dict[str, Any]:
    # Segment by actual task starts so missing/aborted turns cannot be bridged.
    pairs: list[tuple[int, Event, Event, int]] = []
    skipped: Counter[str] = Counter()
    for rows in ledger.files.values():
        starts = [i for i, e in enumerate(rows) if e.kind == "start"]
        for idx, (i, j) in enumerate(zip(starts, starts[1:])):
            k = starts[idx + 2] if idx + 2 < len(starts) else len(rows)
            a, b = rows[i], rows[j]

            def main(e: Event) -> bool:
                return e.kind == "usage" and ledger.roles.get(e.response) != "review"

            left = next((e for e in reversed(rows[i:j]) if main(e)), None)
            right = next((e for e in rows[j:k] if main(e)), None)
            done = next(
                (e for e in rows[i:j] if e.kind == "end" and e.turn == a.turn), None
            )
            end = next(
                (e for e in rows[j:k] if e.kind == "end" and e.turn == b.turn), None
            )
            if not left or not right or not done or not end or end.ttft is None:
                skipped["incomplete"] += 1
                continue
            if (
                a.thread != b.thread
                or a.thread != left.thread
                or b.thread != right.thread
                or a.turn == b.turn
                or a.turn != left.turn
                or b.turn != right.turn
                or not left.model
                or left.model != right.model
                or any(
                    ledger.roles.get(e.response) != "ordinary" for e in (left, right)
                )
            ):
                skipped["identity"] += 1
                continue
            if (
                done.ms is None
                or b.ms is None
                or done.ms > b.ms
                or done.line < left.line
                or end.line < right.line
                or any(
                    e.kind in ("compact", "invalid", "abort", "unknown", "meta")
                    and left.line < e.line < right.line
                    for e in rows[i:k]
                )
            ):
                skipped["order_or_barrier"] += 1
                continue
            gap = b.ms - done.ms
            pairs.append(
                (
                    0 if gap < 300000 else 1 if gap < 1800000 else 2,
                    left,
                    right,
                    end.ttft,
                )
            )
    common = {(r.thread, r.model) for g, _, r, _ in pairs if g == 0} & {
        (r.thread, r.model) for g, _, r, _ in pairs if g == 2
    }

    def groups(restrict: bool = False, band: int | None = None) -> dict[str, Any]:
        report = {}
        for g, name in enumerate(("lt_5m", "5_to_30m", "ge_30m")):
            sub = [
                (r, t)
                for group, l, r, t in pairs
                if g == group
                and (not restrict or (r.thread, r.model) in common)
                and (band is None or band == min((l.inp or 0) // 100000, 3))
            ]
            report[name] = usage([r for r, t in sub]) | {
                "ttft_ms_median": mid(t for r, t in sub)
            }
        return report

    return dict(
        all=groups(),
        common_threads_and_models=groups(True),
        skipped=dict(skipped),
        prior_input_bands_100k={str(i): groups(band=i) for i in range(4)},
    )


class PayloadProfiler:
    @staticmethod
    def measure(ledger: Ledger) -> dict[str, Any]:
        outputs = [
            e for rows in ledger.files.values() for e in rows if e.kind == "result"
        ]

        def summary(data: list[Event]) -> dict[str, Any]:
            sizes = sorted(e.size for e in data)
            media = [e.size for e in data if e.images or e.audio]
            totals = {
                k: sum(getattr(e, k) for e in data)
                for k in (
                    "text",
                    "image_bytes",
                    "audio_bytes",
                    "audio",
                    "images",
                    "dup_images",
                    "dup_image_bytes",
                )
            }
            return dict(
                n=len(data),
                bytes=sum(sizes),
                media_rows=len(media),
                media_bytes=sum(media),
                row_fraction=ratio(len(media), len(data)),
                byte_fraction=ratio(sum(media), sum(sizes)),
                image_dedup_byte_fraction=ratio(
                    totals["dup_image_bytes"], totals["image_bytes"]
                ),
                quantiles={
                    "50": mid(sizes),
                    **{
                        str(p): sizes[ceil(len(sizes) * p / 100) - 1] if sizes else None
                        for p in (95, 99, 100)
                    },
                },
                **totals,
            )

        per_thread: dict[int, list[Event]] = defaultdict(list)
        for e in outputs:
            per_thread[e.thread].append(e)
        return summary(outputs) | {"threads": [summary(g) for g in per_thread.values()]}


def _unavailable() -> dict[str, str]:
    return {"status": "unavailable", "reason": "adapter_unsupported"}


def analyze(
    events: Iterable[Event], *, capabilities: Capabilities | None = None
) -> dict[str, Any]:
    caps = capabilities or Capabilities()
    ledger = Ledger.reconcile(events)
    return dict(
        schema=1,
        evidence="observed",
        capabilities=caps.to_dict(),
        audit=ledger.audit,
        compaction=(
            WindowBuilder.build(ledger)
            if caps.compaction_markers
            and caps.reliable_response_id
            and caps.cache_usage
            else _unavailable()
        ),
        idle=(
            idle_report(ledger)
            if caps.task_timing and caps.cache_usage
            else _unavailable()
        ),
        payload=(
            PayloadProfiler.measure(ledger) if caps.tool_payloads else _unavailable()
        ),
    )

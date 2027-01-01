"""Build one usage ledger, keeping event order separate from row identity."""
from __future__ import annotations
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from typing import Any, Iterable
from .privacy import Event


def valid(e: Event) -> bool:
    return e.inp is not None and e.cached is not None and 0 <= e.cached <= e.inp


def unc(e: Event) -> int:
    assert e.inp is not None and e.cached is not None
    return e.inp - e.cached


def conflict(rows: list[Event]) -> bool:
    # Compare non-missing values, including disagreements between secondary
    # records. A long duplicate chain must stay linear in the number of rows.
    if len(rows) < 2:
        return False
    for field in ("thread", "model", "inp", "cached", "written", "out"):
        values = {getattr(e, field) for e in rows}
        values.discard(None)
        if field in ("thread", "model"):
            values.discard(0)
        if len(values) > 1:
            return True
    return len({e.turn for e in rows if e.kind == "usage" and e.turn}) > 1


@dataclass
class Ledger:
    files: dict[int, list[Event]]
    roles: dict[int, str]
    audit: dict[str, Any]

    @classmethod
    def reconcile(cls, events: Iterable[Event]) -> Ledger:
        files: dict[int, list[Event]] = defaultdict(list)
        entries: dict[int, list[Event]] = defaultdict(list)
        counts: Counter[str] = Counter()
        compacts: Counter[int] = Counter()
        kinds: Counter[str] = Counter()
        threads: set[int] = set()
        parents: list[int] = []
        calls: Counter[tuple[int, int]] = Counter()
        results: Counter[tuple[int, int]] = Counter()
        for e in events:
            kinds[e.kind] += 1
            files[e.file].append(e)
            if e.kind == "meta":
                threads.add(e.thread)
                if e.parent:
                    parents.append(e.parent)
            if e.kind in {"usage", "secondary", "invalid"}:
                if not e.response:
                    counts["missing_id"] += 1
                else:
                    entries[e.response].append(e)
            if e.kind == "compact" and e.response:
                compacts[e.response] += 1
            if e.kind in {"call", "result"}:
                if e.call:
                    (calls if e.kind == "call" else results)[e.thread, e.call] += 1
                else:
                    counts["missing_" + e.kind + "_id"] += 1
        roles: dict[int, str] = {}
        accepted: set[Event] = set()
        role_counts: Counter[str] = Counter()
        role_tokens: Counter[str] = Counter()
        for rid, rows in entries.items():
            primary = [e for e in rows if e.kind == "usage"]
            secondary = [e for e in rows if e.kind == "secondary"]
            counts["repeated_primary"] += max(len(primary) - 1, 0)
            counts["repeated_secondary"] += max(len(secondary) - 1, 0)
            if any(not valid(e) or e.kind == "invalid" for e in rows):
                counts["invalid_groups"] += 1
                continue
            if conflict(rows):
                counts["conflicts"] += 1
                continue
            if not primary:
                counts["secondary_only"] += 1
                counts["secondary_only_input"] += secondary[0].inp or 0
                continue
            # A repeated primary cannot be counted twice, even across inherited files.
            item = primary[0]
            # A review model may compact its own thread. Count the intersection once.
            review = any(e.review for e in primary)
            if review and rid in compacts:
                counts["review_compactions"] += 1
            if secondary:
                counts["overlap"] += 1
                counts["overlap_input"] += item.inp or 0
            role = (
                "review_compact"
                if review and rid in compacts
                else "review"
                if review
                else "compact"
                if rid in compacts
                else "ordinary"
                if item.model and item.turn and item.thread
                else "unknown"
            )
            roles[rid] = role
            role_counts[role] += 1
            role_tokens[role] += unc(item)
            accepted.add(item)
            counts["primary_input"] += item.inp or 0
        counts["unmatched_compactions"] = sum(r not in roles for r in compacts)
        counts["missing_parents"] = sum(t not in threads for t in parents)
        counts["orphan_results"] = (
            sum((results - calls).values()) + counts["missing_result_id"]
        )
        counts["pending_calls"] = (
            sum((calls - results).values()) + counts["missing_call_id"]
        )
        counts["unique_primary"] = len(accepted)
        counts["files"] = len(files)
        counts["threads"] = len(threads - {0})
        counts["snapshots"] = sum(
            bool(row.snapshot) for group in files.values() for row in group
        )
        counts["linked_snapshots"] = sum(
            row.snapshot in roles
            for group in files.values()
            for row in group
            if row.snapshot
        )
        # Preserve duplicate/conflicting primary rows as barriers, never skip across them.
        for file, rows in files.items():
            timeline = []
            for e in sorted(rows, key=lambda r: r.line):
                if e.kind == "secondary":
                    continue
                if e.kind == "usage" and e not in accepted:
                    e = replace(e, kind="invalid")
                elif e.kind == "compact" and compacts[e.response] != 1:
                    e = replace(e, response=0)
                timeline.append(e)
            files[file] = timeline
        total = counts["primary_input"] + counts["secondary_only_input"]
        return cls(
            dict(files),
            roles,
            dict(
                events=dict(kinds),
                counts=dict(counts),
                roles=dict(role_counts),
                uncached_by_role=dict(role_tokens),
                unique_responses=len(entries),
                union_input=total,
                overlap_bias=counts["overlap_input"] / total if total else None,
            ),
        )

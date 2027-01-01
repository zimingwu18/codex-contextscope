"""Deterministic block model. No provider tokenizer, billing, or KV introspection."""
from __future__ import annotations
from dataclasses import dataclass, replace
from statistics import median
from typing import Literal, Sequence

Policy = Literal["K", "F", "P", "B", "S", "M"]
POLICIES: tuple[Policy, ...] = ("K", "F", "P", "B", "S")


@dataclass(frozen=True, slots=True)
class Config:
    window: int = 131072
    reserve: int = 16384
    recent: int = 20000
    summary: int = 1024
    budget: int = 262144
    grain: int = 128
    read: float = 0.1
    write: float = 3
    ttl: int | None = 1800
    predicted_ttl: int | None = 1800
    horizon: int = 4
    fetch_prior: float = 0.25
    local: bool = True
    fetch: bool = True
    shared: bool = False
    value_cache: bool = True
    ignore_gap: bool = False
    # Opt-in ablation. Only the lookahead rollout changes, not live limits.
    forecast_at_capacity: bool = False

    def __post_init__(self) -> None:
        if (
            min(
                self.window - self.reserve,
                self.reserve,
                self.recent,
                self.summary,
                self.grain,
                self.horizon,
            )
            <= 0
            or self.budget < 64
            or not 0 <= self.read <= 1
            or not 0 <= self.fetch_prior <= 1
            or self.write < 0
            or any(t is not None and t < 0 for t in (self.ttl, self.predicted_ttl))
        ):
            raise ValueError("invalid parameters")

    @property
    def capacity(self) -> int:
        return self.window - self.reserve


@dataclass(frozen=True, slots=True)
class Block:
    # Each tool block represents an indivisible call/result pair. Facts live
    # at the tail, deliberately making byte truncation lossy.
    key: int
    tokens: int
    size: int = 0
    facts: tuple[int, ...] = ()
    version: str = "raw"
    pinned: bool = False
    refs: tuple[int, ...] = ()


History = tuple[Block, ...]


@dataclass(frozen=True)
class Step:
    user: Block
    tool: Block
    gap: int
    query: tuple[int, ...]


@dataclass(frozen=True)
class Workload:
    initial: History
    steps: tuple[Step, ...]
    # Truth and requests to fetch are separate from the policy input.
    required: tuple[frozenset[int], ...]


@dataclass(frozen=True, slots=True)
class Charge:
    purpose: str
    inp: int
    prefix: int
    cached: int
    output: int
    cost: float


@dataclass(frozen=True, slots=True)
class State:
    history: History
    main: History
    summary_cache: History = ()
    summary_age: int = 0


class CapacityError(ValueError):
    def __init__(self, reason: str, paid: tuple[Charge, ...] = ()) -> None:
        super().__init__(reason)
        self.paid = paid


def length(history: History) -> int:
    return sum(b.tokens for b in history)


def prefix(a: History, b: History) -> int:
    total = 0
    for left, right in zip(a, b):
        if left != right:
            break
        total += left.tokens
    return total


def charge(
    previous: History, current: History, gap: int, output: int, purpose: str, c: Config
) -> Charge:
    n = length(current)
    if n + output > c.window or (purpose != "summary" and n > c.capacity):
        raise CapacityError(purpose + "_overflow")
    common = prefix(previous, current)
    # Prefix length is an upper bound. Survival and quantization are explicit.
    alive = c.ttl is None or gap < c.ttl
    h = (common // c.grain) * c.grain if alive else 0
    return Charge(purpose, n, common, h, output, n - h + c.read * h + c.write * output)


def compact(history: History, c: Config, key: int) -> tuple[History, int]:
    cut = len(history)
    recent = 0
    while cut and recent < c.recent:
        cut -= 1
        recent += history[cut].tokens
    old = history[:cut]
    fixed = tuple(b for b in old if b.pinned)
    compressible = tuple(b for b in old if not b.pinned)
    size = min(c.summary, length(compressible))
    if not size:
        raise CapacityError("nothing_compressible")
    # A synthetic fact or reference costs 128 summary tokens. Retain only
    # atoms actually present; never infer previously dropped evidence.
    atoms = [
        (is_ref, i)
        for b in compressible
        for is_ref, ids in ((False, b.facts), (True, b.refs))
        for i in ids
    ]
    kept = atoms[max(0, len(atoms) - size // 128) :]
    summary = Block(
        key,
        size,
        facts=tuple(i for ref, i in kept if not ref),
        version="summary",
        refs=tuple(i for ref, i in kept if ref),
    )
    return fixed + (summary,) + history[cut:], size


def limit(tool: Block, action: str, c: Config) -> Block:
    if tool.pinned or tool.size <= c.budget:
        return tool
    if action == "clip":
        return replace(
            tool,
            version="clip",
            tokens=max(1, tool.tokens * c.budget // tool.size),
            size=c.budget,
            facts=(),
            refs=(),
        )
    if action in ("ref", "ref+compact"):
        return Block(tool.key, 32, 64, version="ref", refs=(tool.key,))
    return tool


@dataclass(frozen=True)
class Transition:
    state: State
    charges: tuple[Charge, ...]
    payload: int

    @property
    def cost(self) -> float:
        return sum(x.cost for x in self.charges)


def advance(
    state: State, user: Block, tool: Block, gap: int, action: str, c: Config
) -> Transition:
    incoming = limit(tool, action, c)
    history = state.history + (user, incoming)
    main = state.main
    other = state.summary_cache
    age = state.summary_age + gap
    charges = []
    if "compact" in action:
        reduced, tokens = compact(history, c, tool.key)
        charges.append(
            charge(
                main if c.shared else other,
                history,
                gap if c.shared else age,
                tokens,
                "summary",
                c,
            )
        )
        if c.shared:
            main = history
            gap = 0
        else:
            other = history
            age = 0
        history = reduced
    try:
        charges.append(charge(main, history, gap, 128, "ordinary", c))
    except CapacityError as exc:
        raise CapacityError(str(exc), tuple(charges)) from None
    out = Block(tool.key, 128, version="answer")
    return Transition(
        State(history + (out,), history, other, age), tuple(charges), incoming.size
    )


def fixed(state: State, user: Block, tool: Block, c: Config, policy: Policy) -> str:
    if policy == "K":
        return "keep"
    if policy == "M":
        return "compact"
    action = "clip" if policy == "B" else "keep"
    n = length(state.history) + user.tokens + limit(tool, action, c).tokens
    threshold = c.capacity if policy == "P" else 0.8 * c.capacity
    if n > threshold:
        return "clip+compact" if policy == "B" else "compact"
    return action


def execute(
    state: State, user: Block, tool: Block, gap: int, action: str, c: Config
) -> Transition:
    if action == "clip+compact":
        return advance(state, user, limit(tool, "clip", c), gap, "compact", c)
    return advance(state, user, tool, gap, action, c)


def decide(
    state: State, user: Block, tool: Block, gap: int, recent: Sequence[int], c: Config
) -> str:
    """Receding horizon. No query, answer key, future gaps or remaining length."""
    estimate = replace(c, ttl=c.predicted_ttl, read=c.read if c.value_cache else 1)
    choices = ["keep", "compact"]
    if c.local and tool.size > c.budget and not tool.pinned:
        choices += ["ref", "ref+compact"]
    growth = int(median(recent[-4:])) if recent else tool.tokens
    ranked = []
    for action in choices:
        try:
            first = execute(
                state, user, tool, 0 if c.ignore_gap else gap, action, estimate
            )
        except CapacityError:
            continue
        cost = first.cost
        cur = first.state
        if action.startswith("ref") and c.fetch:
            # Expected incremental cost of a read, charged even if no future
            # query is visible. Do not inspect the workload's required facts.
            cost += c.fetch_prior * (
                tool.tokens + estimate.read * length(cur.history) + 32 * c.write
            )
        successful = 1
        for k in range(1, c.horizon):
            future = Block(-10000 - k, growth)
            prompt = Block(-20000 - k, user.tokens)
            # F may insert a summary that is not needed to fit the forecast.
            # Compare against delaying that fallback until capacity is reached.
            follow = fixed(
                cur, prompt, future, estimate, "P" if c.forecast_at_capacity else "F"
            )
            try:
                t = execute(cur, prompt, future, 0, follow, estimate)
            except CapacityError:
                break
            cost += t.cost
            cur = t.state
            successful += 1
        # Prefer candidates feasible for the entire forecast. Never let a
        # truncated horizon win simply by paying for fewer future requests.
        ranked.append((-successful, cost, "compact" in action, "ref" in action, action))
    if not ranked:
        raise CapacityError("no_feasible_action")
    return min(ranked)[-1]


@dataclass(frozen=True)
class Record:
    action: str
    charges: tuple[Charge, ...]
    payload: int
    first: int
    found: int
    needed: int

    @property
    def cost(self) -> float:
        return sum(x.cost for x in self.charges)


@dataclass(frozen=True)
class Run:
    records: tuple[Record, ...]
    failure: str | None = None
    partial: tuple[Charge, ...] = ()

    @property
    def cost(self) -> float:
        return sum(r.cost for r in self.records) + sum(ch.cost for ch in self.partial)

    @property
    def complete(self) -> bool:
        return self.failure is None and all(r.found == r.needed for r in self.records)


def replay(work: Workload, c: Config, policy: Policy) -> Run:
    if policy not in (*POLICIES, "M") or len(work.steps) != len(work.required):
        raise ValueError("invalid workload or policy")
    state = State(work.initial, work.initial)
    history_sizes: list[int] = []
    records: list[Record] = []
    catalog: dict[int, Block] = {}
    for idx, step in enumerate(work.steps):
        tool = step.tool
        catalog[tool.key] = tool
        try:
            if policy == "S":
                action = decide(state, step.user, tool, step.gap, history_sizes, c)
            else:
                current: Policy = "K" if policy == "M" and idx > 0 else policy
                action = fixed(state, step.user, tool, c, current)
            t = execute(state, step.user, tool, step.gap, action, c)
        except CapacityError as exc:
            return Run(tuple(records), str(exc), exc.paid)
        history_sizes.append(tool.tokens)
        state = t.state
        charges = t.charges
        payload = t.payload
        visible = {x for b in state.history for x in b.facts}
        first = len(visible & work.required[idx])
        handles = {x for b in state.history for x in b.refs}
        fetch = next(
            (key for key in step.query if key in handles and key not in visible), None
        )
        if c.fetch and fetch is not None:
            block = replace(catalog[fetch], version="retrieved")
            updated = state.history + (block,)
            try:
                fee = charge(state.main, updated, 0, 32, "fetch", c)
            except CapacityError as exc:
                return Run(tuple(records), str(exc), charges)
            charges += (fee,)
            payload += block.size
            state = replace(
                state,
                history=updated + (Block(fetch, 32, version="receipt"),),
                main=updated,
            )
            visible.update(block.facts)
        needed = work.required[idx]
        records.append(
            Record(action, charges, payload, first, len(visible & needed), len(needed))
        )
    return Run(tuple(records))


def break_even(keep: Run, immediate: Run) -> dict[str, object]:
    gain = 0.0
    curve = []
    for a, b in zip(keep.records, immediate.records):
        gain += a.cost - b.cost
        curve.append(round(gain, 8))
    first = next((i for i, v in enumerate(curve, 1) if v >= 0), None)
    last_loss = max((i for i, v in enumerate(curve, 1) if v < 0), default=0)
    persistent = last_loss + 1 if last_loss < len(curve) else None
    return dict(
        common=len(curve),
        gains=curve,
        first=first,
        persistent=persistent,
        status="incomparable"
        if not curve
        else "censored"
        if first is None
        else "reached",
        keep_failure=keep.failure,
        immediate_failure=immediate.failure,
    )

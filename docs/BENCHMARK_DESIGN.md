# ContextScope Benchmark Protocol

[English](BENCHMARK_DESIGN.md) · [简体中文](zh-CN/BENCHMARK_DESIGN.md)

All thresholds, budgets, and seeds below are public synthetic benchmark parameters. Observed local Codex trace samples are documented in [Evidence & Forensic Slice](EVIDENCE.md), and full experimental results appear in [Experiment Records](EXPERIMENTS.md). This protocol defines evaluation criteria without assuming positive savings.

## 1. Three Falsifiable Hypotheses

| Hypothesis | Test method | What would falsify it |
|---|---|---|
| H1: Compaction shrinks single-turn input yet can raise cumulative input and summary cost on short tasks | Fork from the same pre-warmed prefix (keep vs. compact once), scan horizon and cache discount `r`, track first & persistent break-even | Compaction is cheaper across all feasible short windows and cost parameters |
| H2: Long idle gaps alter the value of preserving prefixes, so fixed thresholds can mis-time compaction | Stratify real traces by idle gap; vary cache-survival regimes on identical synthetic workloads comparing fixed vs. adaptive policies | Action rankings stay invariant across survival regimes and removing gap features changes nothing |
| H3: Sizing tool results by raw bytes alone clips the wrong items when downstream queries require tail evidence | Fix evidence queries while independently varying bytes, simulated tokens, and reuse frequency; compare byte clipping vs. retrievable references | Byte clipping matches evidence completeness or retrieval overhead erases all gains |

## 2. Observational Group O · Real Codex Traces

Describes observed behavior only; never subtracts observed metrics directly against simulated policies. Keeps all valid records and reports missingness explicitly. Event fields are defined in [Architecture](ARCHITECTURE.md).

**O1 Compaction triplets.** Same file, thread, turn, and known model. Exclude `codex-auto-review` calls; around each top-level `compacted` marker, require strict sequence `P → M → compacted → R1` where `M` is verified by `compaction_response_id` with no intervening corrupt barriers or extra compactions. Report all exclusion reasons. Track `R2`–`R4` until any boundary and report both per-position counts and the complete-window subset.

- Compute `U = I − H` per response; report both per-response median `H/I` and weighted `ΣH/ΣI` (neither is request hit probability).
- Report P, M, R1 separately alongside `U(R1) − U(P)` median, sum, direction counts, and thread-equal medians. Count M once.
- Negative control: adjacent non-compacted ordinary calls in the same file, thread, turn, and model within ±10% of P's input tokens (sampled without replacement). Report matched coverage.

**O2 Idle stratification.** Measure elapsed milliseconds from previous task completion to next task start within the same file, thread, and model with no intervening compaction, abort, or barrier. Link next task's first ordinary usage and task-level TTFT across `< 5 min`, `5 to < 30 min`, and `>= 30 min` bins, plus the matched `(thread, model)` subset and 100k prior-input bands. These bins are descriptive only and are never used to infer server TTL.

**O3 Tool payloads.** Measure uncompressed full JSONL lines including line endings. Report P50/P95/P99, max, multimodal row/byte fractions, per-thread breakdown, separated text/image/audio UTF-8 byte totals, and in-memory exact SHA-256 image-URL deduplication ceiling. Never convert JSONL bytes into network bandwidth or visual tokens.

**O4 Ledger audit.** Report raw event counts, unique response IDs, duplicate sources, conflicts, missing references, role coverage, and review share. Keep primary and secondary views separate; compare naive sum vs. deduplicated union strictly as a local accounting-bias metric.

## 3. Controlled Policies

| Policy | Rule | Role |
|---|---|---|
| **K** · Keep all | Append raw blocks only; fail on capacity overflow | Feasibility baseline for H1 |
| **F** · Fixed threshold | Compact when projected input exceeds 80% of available capacity, keeping latest 20,000 simulated tokens | Executable primary cost baseline |
| **P** · Pi-style | Trigger at `window − reserve` (16,384), keep recent 20,000 tokens, summarize older blocks | Public competitor mechanism reference (never labeled live Pi measurement) |
| **B** · Byte-clip | Apply F plus fixed per-tool byte clipping (preserving call metadata) | Information-loss control |
| **S** · ContextScope | Within capacity and dependency constraints, evaluate `keep`, `ref`, `compact`, and `ref+compact` over a 4-step lookahead | Tests joint cache, payload, and retrieval trade-offs |

From public docs, [Pi's compaction spec](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/compaction.md) specifies reserve and keep-recent budgets. Policy **P** reproduces only the trigger and split rule without running Pi's model summarizer, retries, or branching.

**Unified action semantics.** Decisions occur after a tool output arrives and before the next ordinary request. Available capacity `Q = W − reserve`. All post-action contexts must satisfy `length <= Q`, and summary calls must fit within `W`. Recent blocks accumulate newest-first on indivisible dependency boundaries; pinned system prefixes and incomplete call/result pairs are never dropped.

**S decision rule.** Uses past and current visible state only: forecasts future tool growth as the median of the last 4 tool sizes (cold-start: current tool), evaluates 4 future ordinary steps under the configured cache-survival model with a fixed-threshold fallback, tracks each candidate's own cache state, and prices expected retrieval with `fetch_prior` without reading future queries, answer keys, or remaining task length. Ties favor fewer prefix mutations, then fewer retrievals.

## 4. Replay Mechanics

1. Generate deterministic system prefix, tool call/result blocks, user turns, idle gaps, queries, and atomic facts with independent byte and token parameters. Copy identical initial state to every policy.
2. Synthetic summaries hold at most `summary // 128` (default 8) most recent facts or references from compressible blocks and mint a new block version. Queries request evidence by tool reference; explicit retrieval incurs a `fetch` charge. Summaries never invent dropped facts.
3. Prefix cache compares only the immediately preceding request in the same cache domain, computing longest matching block prefix `L` and quantized hits `H = grain * floor(L / grain)` when alive (`0` otherwise). Summary calls default to an isolated cache domain, with a shared-domain ablation.
4. S observes only the current gap; cache survival uses the scenario's TTL while S predicts with `predicted_ttl` (enabling misprediction tests). Per [OpenAI prompt caching docs](https://developers.openai.com/api/docs/guides/prompt-caching/), identical prefixes represent a reuse upper bound only.
5. Every step logs input length, prefix length, cached/uncached tokens, ordinary/summary/fetch charges, capacity status, fact coverage, and failure reason.

## 5. Cost, Break-Even & Quality Gates

Normalized per-request cost (uncached weight `1`, cache-read weight `r`, output weight `w`):

```text
cost = (I - H) + r × H + w × O
C(policy, n) = sum of first n ordinary requests plus associated summary and fetch calls
G(n) = C(K, n) - C(M, n)
```

Branches **K** and **M** share the same pre-warmed prefix; **M** compacts once at step 1 and appends thereafter. First break-even is the earliest `n` with `G(n) >= 0`; persistent break-even holds from `n` through the end of the common feasible window. Unreached windows are right-censored; overflow stops comparison and never fills zero/infinite cost.

- Primary metric: per-seed `(S − F) / F` computed strictly on pairs where both policies complete with 100% required facts preserved, reported alongside full-sample feasibility, evidence completeness, and eligible pair coverage.
- Evidence recall: post-retrieval satisfied facts divided by total required facts, reported alongside first-pass recall, all-facts query success rate, and extra fetch count. This is a retrievability proxy only, not real coding-task pass rate.
- Secondary metrics: cumulative uncached tokens `U`, `ΣH/ΣI`, prefix bound `ΣL/ΣI`, payload bytes, peak context, summary count, recovery curves, and break-even distributions. Simulation does not fabricate server TTFT.

## 6. Experiment Matrix & Ablations

Fixed upfront; no post-hoc parameter cherry-picking.

| Dimension | Configuration |
|---|---|
| Scenarios | `short` (early exit), `long` (approaching capacity), `resume` (post-idle recovery), `media` (multimodal tail + old-evidence lookback) |
| Defaults | `W = 131,072`, `reserve = 16,384`, `grain = 128`, `r = 0.1`, `w = 3`, `budget = 256 KiB`, `fetch_prior = 0.25` |
| Lengths | 1, 4, 16, 64 ordinary requests (deduplicated at natural task limit) |
| Sensitivity | `r ∈ {0, 0.1, 0.5, 1}`; survival: always, never, 5m, 30m, 60m, mispredicted TTL |
| Single-factor ablations | `value_cache=False`, `ignore_gap=True`, `local=False`, `fetch=False`, `shared=True`, `horizon=1`, plus opt-in `forecast_at_capacity=True` |
| Seeds & stats | Quick: seed 17; Full: seeds 0–29 (holdout: 30–59); 2,000-resample 95% bootstrap CIs when `n >= 10`, else per-group directions and leave-one-out medians |

## 7. Reproduction Entry Points & Acceptance Contract

```bash
python -m benchmarks.run --suite quick
python -m benchmarks.run --suite full --output results/full
python -m pytest -q
```

Modules: `benchmarks/generate.py` (workloads), `benchmarks/run.py` (runner & invariants), `benchmarks/scenarios/` (configs), `benchmarks/expected/` (hand-verified synthetic fixture). Local trace analysis stays outside default benchmarks and CI.

**Acceptance baseline:** synthetic ground-truth deduplication and role attribution must match row-for-row; privacy tests verify snapshot duplicates, missing IDs, cross-file inheritance, aborts, corrupt/oversized lines, fake paths, and media leakage; unit tests verify zero-cache, mutated first block, pure append, break-even, overflow, incomplete retrieval, and tie-breaking. Preset savings targets are never test assertions.

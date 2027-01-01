# Context Shrank by 90%, Yet Uncached Tokens Jumped Nearly 9x

[English](TECHNICAL_REPORT.md) · [简体中文](zh-CN/TECHNICAL_REPORT.md)

## 1. One Compaction, Three Bills

When Codex reads files and runs tests across a long session, the first ordinary request after compaction sees a **90.57%** drop in median input tokens, yet its median uncached input jumps **8.96x**. Deciding whether compaction actually pays off requires accounting for the summary call and the subsequent requests together.

## 2. Whose Request Was Line 385?

**[Observed on local Codex traces]** Across 310 local Codex rollout files, I found 43 top-level `compacted` markers. The naive first pass grabbed the nearest usage record before and after each marker and compared them—producing an apparent **33.2x** jump.

That number did not survive a single ID join.

### The record 11 milliseconds earlier

The four lines below come from the same JSONL file, keeping uncompressed line numbers and exact token counts while zeroing timestamps relative to line 381. To avoid exposing session identifiers, the last column only indicates whether `response_id` equals line 386's `compaction_response_id`:

```text
line  timestamp Δms  type                input_tokens  cached_input_tokens  same ID
 381              0  token_usage_record       449777               446336       no
 385         163304  token_usage_record       453234               453120       yes
 386         163315  compacted                     —                    —        —
 397         171145  token_usage_record        25103                13568       no
```

Line 385 sits just 11 ms before the `compacted` marker, and its `response_id` matches the compaction call itself. Treating it as the prior ordinary request puts **114** uncached input tokens in the denominator. Stepping back within the same turn, line 381 had **3,441** uncached input tokens, while the post-compaction request (line 397) had **11,535**. Timestamp deltas reflect log ordering only and cannot separate network, queueing, and server compute latency.

I replaced the naive pair with a strict triplet: **P** (pre-compaction ordinary candidate), **M** (the compaction call verified by `compaction_response_id`), and **R1** (first post-compaction ordinary candidate). Roles are backfilled by ID before scanning in file order; pairing stops on missing IDs, turn/model switches, or corrupt barriers. [WindowBuilder](../contextscope/observe.py) records every exclusion reason.

Of the 43 markers, 16 lacked a usable compaction response ID, 9 had incomparable neighbor models, and 1 occurred inside a review call. The remaining **17 windows** span 7 threads—and in all 17, the v1 baseline had mistakenly used M.

| Position | Median input tokens | Median uncached input tokens | Median cached fraction |
|---|---:|---:|---:|
| P | 244,729 | 1,287 | 99.59% |
| M | 245,507 | 347 | 99.90% |
| R1 | 23,078 | 11,535 | 50.78% |
| R2 | 24,060 | 3,010 | 87.41% |
| R3 | 26,211 | 1,672 | 94.92% |
| R4 | 29,439 | 1,150 | 95.66% |

Per-response uncached input is `U = input_tokens − cached_input_tokens`. The erroneous 33.2x came from `11,535 / 347`. The headline **8.96x** is `11,535 / 1,287` (ratio of medians); the median of pairwise ratios is **8.99x**. Cached input fraction is computed per response and describes token reuse share, not request-level cache-hit probability.

### Why the sum points in the opposite direction

Uncached input increased in **16 of 17** windows, with a pairwise median delta of **+10,244**. Matched non-compacted adjacent pairs in the same turn and model (within ±10% prior input) matched 15/17 windows with a median delta of **−260**. Under leave-one-thread-out sensitivity, the compacted median delta stays between **+9,326** and **+10,696**.

Summing instead of taking medians flips the sign: `ΣU(P) = 454,608` vs. `ΣU(R1) = 208,768` (**−245,840**). The single decreasing outlier dropped from 432,654 to 8,228—enough to reverse the unweighted sum without changing the typical direction.

Observed logs describe what happened, not the unobserved counterfactual (what the next request would have cost *without* compacting). P precedes the decision and cannot stand in for that counterfactual, and M itself consumed 18,653 uncached input tokens.

### Second misattribution: cross-file guardian mirroring

On its first full run, the strict ledger flagged 2,377 conflicts. Inspecting raw fields showed all 2,377 occurred across separate files with identical `usage` objects: the secondary `event_msg.raw_response_completed` carried guardian metadata and the same `response_id`, but no explicit `thread_id`. Inheriting the enclosing file's thread manufactured false conflicts.

The [corrected projection](../contextscope/adapters/codex.py) keeps unknown origins unset (`0`) rather than guessing:

```python
thread = self.ref("thread", p.get("thread_id")) or (self.thread if primary else 0)
```

[Ledger reconciliation](../contextscope/ledger.py) still isolates records whenever two explicit thread IDs or non-null usage fields disagree, and counts responses that are both review and compaction exactly once.

| Source | Responses | Input tokens |
|---|---:|---:|
| Primary `token_usage_record` | 10,514 | 1,506,902,754 |
| Secondary `raw_response_completed` | 2,629 | 250,754,282 |
| Exact overlap by `response_id` | 2,377 | 234,254,741 |
| Deduplicated union | 10,766 | 1,523,402,295 |

Naively summing both streams overcounts by **15.38%**. The remaining 252 unmatched secondary events stay in a separate view. This quantifies a local log-reading pitfall and is not evidence of duplicate billing.

### Third mismatch: bytes vs. tokens

The single largest tool-output line occupied **22,172,881 B** while containing only **158 B** of text—the rest was 6 `input_audio` entries whose `audio_url` fields totaled **22,170,380 B**. A text-only truncation limit barely touches it.

Across all 7,770 tool return lines (781,329,509 B total), the 712 lines containing images or audio (**9.16%**) contributed 754,610,443 B (**96.58%**). Exact content-hash deduplication of image URLs removes only **2.85%** of total image-URL bytes ([CodexAdapter](../contextscope/adapters/codex.py) and [PayloadProfiler](../contextscope/observe.py) compute `image_dedup_byte_fraction` strictly in memory via SHA-256 without exporting URLs or digests).

These three figures map to three separate boundaries: log ingestion needs bounded streaming decompression, tool budgets must recognize media payloads, and model cost must come from actual usage or explicitly labeled simulation rather than converting JSONL bytes into visual tokens or HTTP bandwidth.

## 3. Where Coding Agents Make Context Decisions

**[Public docs / source analysis]** Local trace forensics cover Codex only; Claude Code and Pi runtime performance remain unmeasured locally.

| System | Trigger | Retention | Evaluation takeaway |
|---|---|---|---|
| [Codex compaction path](https://github.com/openai/codex/blob/main/codex-rs/core/src/compact.rs) | Builds and replaces history during compaction | Organizes follow-up context around summary; [API compaction items](https://developers.openai.com/api/docs/guides/compaction/) may be opaque | Boundaries, summary calls, and snapshots must be separated; server prefixes cannot be reconstructed from logs |
| [Claude Code](https://code.claude.com/docs/en/how-claude-code-works) | Auto-summarizes near window limit or on manual focus | Persistent instructions in `CLAUDE.md`; [pre-filtering large tool outputs](https://code.claude.com/docs/en/costs) | Single huge tool outputs can rapidly refill compacted windows; measure source filtering separately from summarization |
| [Pi](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/compaction.md) | Triggers at `window − reserve` | Walks backward to fill recent-retention budget, summarizing older items | Trigger reserve and recent-retention budget are independent knobs; earlier triggers do not guarantee faster break-even |

Our reference policy **P** models Pi's public trigger/retention rule (reserve 16,384 simulated tokens, keep-recent target 20,000) without executing the Pi client or its summarization/retry loop.

Idle gaps also warrant caution. Across adjacent local tasks, 162 pairs with `< 5 min` idle gap had median TTFT **3,314.5 ms** (99.72% cached) vs. 46 pairs with `>= 30 min` at **8,918.5 ms** (9.60% cached). Restricting to `(thread, model)` pairs observed in both buckets kept medians at **3,301 ms** and **9,067 ms**. Per [OpenAI prompt caching docs](https://developers.openai.com/api/docs/guides/prompt-caching/), reuse depends on an active matching cache entry as well as routing, load, and network conditions, so 30 minutes is treated as an observational bin rather than a hard server TTL.

## 4. Putting Policies Back on the Same Request Stream

**[Offline simulation]** Because retention, clipping, and summarization change downstream prompts, ContextScope evaluates counterfactuals on deterministic synthetic workloads with fixed tool outputs and evidence queries, letting each policy control only visible context, cache state, and explicit retrieval.

### Cost unit and break-even

[The replay simulator](../contextscope/sim.py) compares the previous and current block lists strictly from the start to find longest common prefix `L`, quantizing to cache granularity `grain` when cache is alive:

```python
common = prefix(previous, current)
alive = c.ttl is None or gap < c.ttl
h = (common // c.grain) * c.grain if alive else 0
```

With input `I`, simulated cached tokens `H`, and output `O`, normalized per-request cost and cumulative gain are:

```text
C = (I − H) + r × H + w × O
G(n) = cumulative_cost(keep_history) − cumulative_cost(compact_once_at_start)
```

Defaults: `r = 0.1`, `w = 3`, `grain = 128`, separate cache domains for summary vs. ordinary calls. First break-even is the earliest step with `G(n) >= 0`; persistent break-even requires `G >= 0` through the end of the common feasible window. Overflow in either branch ends the comparison as right-censored—never zero-filled.

At 16 steps under defaults, 0/30 seeds break even in `long` and `media` before overflow, whereas 30/30 break even in `resume` (19/30 reach persistent break-even at step 5). Raising `r` from `0.1` to `0.5` makes all 30/30 seeds break even across all three scenarios: cheaper cache reads make preserving stable prefixes much more competitive.

### Evidence gate before cost comparison

Joint policy **S** evaluates `keep`, `ref`, `compact`, and `ref+compact` after each tool output using a 4-step lookahead driven by the median of the last 4 tool sizes—blind to future queries, answer keys, and remaining length. Baseline **F** compacts whenever projected input exceeds 80% of available capacity.

Across 30 seeds at 16 steps, computing `(S − F) / F` per seed over pairs where both policies complete with 100% required facts retrievable (95% bootstrap CI over 2,000 resamples):

| 16-step scenario | Eligible pairs | Payload bytes | Uncached input | Normalized cost | 95% CI |
|---|---:|---:|---:|---:|---:|
| Long toolchain | 24/30 | 0.00% | +14.86% | +7.52% | −9.96% to +9.41% |
| Interrupted resume | 30/30 | 0.00% | −21.58% | **−17.79%** | −19.89% to −16.14% |
| Media-heavy | 26/30 | −44.55% | −22.08% | **−8.49%** | −10.38% to −5.01% |

Against Pi-style **P**, S costs **+21.89%** more on `long` (27 eligible pairs)—baseline choice matters. Full matrix covers 15 configs × 14 scenario/length pairs × 30 seeds (6,300 runs; seeds are shared across configs and are not 6,300 independent users).

In `media`, pure byte-clipping **B** achieves **98.75%** median cached fraction with **0%** evidence recall because the generator deliberately places required facts at the tail of over-budget media blocks. S reaches **43.75%** median first-pass recall, performs a median of **9** retrievals to bring final median recall to **100%**, and still misses full evidence on 2/30 seeds.

At **64 steps**, F and S complete all 30 seeds yet preserve 100% evidence on **0/30** seeds because default summaries hold at most 8 fact/reference atoms (media recall drops to 68.75% for F and 73.44% for S). Cost deltas are intentionally withheld when quality fails.

### Why did step 16 compact again?

Seed 17 of `long` isolates the failure mode: S cuts total input by **7.71%** yet raises total cost by **12.03%**.

| Policy | Compaction steps | Total input | Uncached input | Ordinary cost | Summary cost | Total cost |
|---|---|---:|---:|---:|---:|---:|
| Fixed threshold F | 3, 13 | 1,086,471 | 324,103 | 224,756.2 | 187,871.6 | 412,627.8 |
| Joint policy S | 1, 9, 16 | 1,002,758 | 385,158 | 223,916.8 | 238,361.2 | 462,278.0 |
| Delayed fallback D | 4, 15 | 1,193,526 | 337,078 | 232,184.2 | 202,826.6 | 435,010.8 |

Ordinary calls saved 839.4 while summaries cost 50,489.6 more (+49,650.2 net) because S triggered a final compaction at step 16 without knowing the task was about to end. Inside the 4-step rollout, the `keep` branch charged an anticipated future summary as soon as forecast input crossed 80% capacity, making immediate compaction appear cheaper.

Variant **D** (`forecast_at_capacity=True`) delays the *lookahead's* fallback trigger from 80% to full capacity without changing live limits. Held-out validation on unseen seeds **30–59**:

| 16-step scenario | Eligible F/S/D | D vs. S cost delta | 95% CI |
|---|---:|---:|---:|
| Long toolchain | 26/30 | **−6.66%** | −11.56% to −4.14% |
| Interrupted resume | 30/30 | **+42.30%** | +35.25% to +46.34% |
| Media-heavy | 19/30 | +11.23% | −2.12% to +19.81% |

Because D regresses sharply on `resume`, it stays an opt-in ablation.

Ablation also falsified our initial hypothesis about idle gaps: ignoring the current idle gap in `decide()` changed 0/30 `resume` pairs (**0.00%** delta), whereas shrinking the lookahead horizon to 1 step raised median cost by **+63.88%** and sharing the summary cache domain flipped S vs. F from **−17.79%** to **+0.86%**. The gain depends on lookahead and cache-domain structure, not explicit idle-gap branching.

See [Experiments & Reproduction](EXPERIMENTS.md) for the full suite commands, or inspect seed 17 directly with:

```bash
python -m benchmarks.run --suite quick --details --output results/trace-demo
```

## 5. Three Transferable Harness Principles

1. **Assign call identity before counting cost.** Keep `response_id`, explicit origin thread, role, and stream source separate; allow missing values and isolate conflicts. One cross-file ownership bug was enough to hide 2,377 valid responses.
2. **Treat compaction as a multi-step decision.** Account separately for ordinary inference, summary generation, and retrieval; track first break-even, persistent break-even, and end-of-horizon truncation.
3. **Gate cost claims on evidence retention.** Always pair cost savings with full-sample feasibility, evidence recall, and eligible pair counts. Future work should promote long-horizon recall failures into repo-level coding tasks verified by real test suites before constructing post-training preference pairs.

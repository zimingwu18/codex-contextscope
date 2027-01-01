# ContextScope Experiment Records

[English](EXPERIMENTS.md) · [简体中文](zh-CN/EXPERIMENTS.md)

This document records empirical findings across three questions: when does a single compaction break even, when do payload budgets drop required evidence, and when does a 4-step cost lookahead help or hurt? Observed traces answer observational questions; offline simulations answer counterfactuals. The two evidence types are never merged.

## 1. Local Codex Trace Observations

Filtering rollout filenames strictly before `2027-01-01` yielded **310 files** across **223 threads** (**869,444,238 B** on disk, **1,105,946,284 B** uncompressed). Raw traces remained read-only and never left the local machine.

**Ledger reconciliation fix.** Our initial parser assigned secondary events lacking an explicit `thread_id` to their enclosing rollout file's thread, flagging 2,377 false conflicts. Raw field inspection confirmed all 2,377 were cross-file guardian `raw_response_completed` events with identical `usage` payloads (2,372 matched `codex-auto-review` primary records; 5 matched non-review records). Keeping unknown secondary origins unset (`0`) eliminates false conflicts while still isolating explicit ID or usage mismatches. One review call also triggered compaction and is counted once in `review_compact`.

| Source | Responses | Input tokens |
|---|---:|---:|
| Primary `token_usage_record` | 10,514 | 1,506,902,754 |
| Secondary `raw_response_completed` | 2,629 | 250,754,282 |
| Exact overlap by `response_id` | 2,377 | 234,254,741 |
| Secondary-only (unmatched) | 252 | 16,499,541 |
| Deduplicated union | 10,766 | 1,523,402,295 |

Naively adding both streams overstates total input by **15.38%**. Primary and secondary views stay separate; neither sum is treated as provider billing.

**Compaction windows.** Of 43 top-level `compacted` markers, 16 lacked a usable `compaction_response_id`, 9 failed strict neighbor matching, and 1 was a review compaction. The remaining **17 windows** span 7 threads and all track cleanly through R4. Each column reports an independent median:

| Request | Input tokens | Uncached input tokens | Cached fraction |
|---|---:|---:|---:|
| P (pre-compaction ordinary) | 244,729 | 1,287 | 99.59% |
| M (compaction call) | 245,507 | 347 | 99.90% |
| R1 | 23,078 | 11,535 | 50.78% |
| R2 | 24,060 | 3,010 | 87.41% |
| R3 | 26,211 | 1,672 | 94.92% |
| R4 | 29,439 | 1,150 | 95.66% |

Ratio of R1 to P median uncached input: **8.96x**. Pairwise median delta: **+10,244** (16 increases, 1 decrease). Thread-equal median delta: **+9,326**; leave-one-thread-out range: **+9,326 to +10,696**. A single outlier dropping from 432,654 to 8,228 flips the unweighted sum to **−245,840**. Negative control (uncompacted adjacent same-turn/same-model pairs within ±10% prior input) matched 15/17 windows with median delta **−260**. See [Evidence & Forensic Slice](EVIDENCE.md) for the sanitized slice.

**Idle gap stratification.** Elapsed time runs from previous task completion to next task start; TTFT belongs to the next task. All figures are medians:

| Idle gap | Pairs | Input tokens | Uncached input | Cached fraction | TTFT (ms) |
|---|---:|---:|---:|---:|---:|
| `< 5 min` | 162 | 190,775.5 | 446.5 | 99.72% | 3,314.5 |
| `5 to < 30 min` | 57 | 157,450 | 620 | 99.56% | 3,790 |
| `>= 30 min` | 46 | 185,327 | 118,331 | 9.60% | 8,918.5 |

Restricting to `(thread, model)` pairs present in both `< 5 min` (131 pairs) and `>= 30 min` (43 pairs) yields median TTFTs of **3,301 ms** and **9,067 ms**. These bins do not establish a fixed server TTL or isolate routing, load, and network differences.

**Tool payloads.** Across 7,770 tool returns (**781,329,509 B** total), 712 records containing images or audio (**9.16%**) account for **754,610,443 B** (**96.58%**). Record byte quantiles: P50 **1,228.5 B**, P95 **459,630 B**, P99 **2,436,859 B**, max **22,172,881 B**. Figures measure uncompressed JSONL lines including framing and cannot be converted directly into network bytes or visual tokens.

**Local parser performance.** Measured on Windows, Python 3.11.7, `zstandard 0.19.0`. After 1 warm-up pass, five full sanitize + reconcile + analyze runs took `8.5995`, `10.1376`, `10.1575`, `10.1669`, and `10.0151` seconds with identical outputs—median **10.1376 s** (**81.79 MiB/s** on source disk bytes). A separate `tracemalloc` pass measured **77.88 MiB** peak Python allocation (excluding native extension buffers; OS file cache not flushed).

## 2. Offline Simulation Results

The [Benchmark Protocol](BENCHMARK_DESIGN.md) evaluates keep-all (**K**), fixed 80% threshold (**F**), Pi-style (**P**), byte-clip (**B**), and 4-step lookahead + reference fetch (**S**). Full matrix: 15 configs × 14 scenario/length combinations × 30 seeds (**6,300 runs**, plus an immediate-compaction branch **M**). Two independent full runs produced identical outputs across all 6,300 cases and 210 summary groups.

**Primary metric:** median of per-seed `(S − F) / F` over eligible pairs where both policies complete with 100% required evidence intact (negative = S cheaper; 95% bootstrap CI over 2,000 seed resamples):

| Scenario | Steps | Eligible pairs | Cost delta | 95% CI |
|---|---:|---:|---:|---:|
| Short | 1 | 30/30 | 0.00% | 0.00% to 0.00% |
| Short | 4 | 30/30 | +227.28% | 0.00% to +247.01% |
| Long toolchain | 1 | 30/30 | +617.75% | +597.87% to +681.25% |
| Long toolchain | 4 | 30/30 | −13.16% | −14.42% to −12.48% |
| Long toolchain | 16 | 24/30 | +7.52% | −9.96% to +9.41% |
| Interrupted resume | 1 | 30/30 | +34.92% | +31.73% to +35.32% |
| Interrupted resume | 4 | 30/30 | −38.91% | −39.59% to −37.05% |
| Interrupted resume | 16 | 30/30 | −17.79% | −19.89% to −16.14% |
| Media-heavy | 1 | 30/30 | +73.36% | +67.65% to +533.46% |
| Media-heavy | 4 | 30/30 | −12.08% | −16.38% to −2.26% |
| Media-heavy | 16 | 26/30 | −8.49% | −10.38% to −5.01% |
| Long / Resume / Media | 64 each | 0/30 each | n/a | — |

**64-step failure.** F and S finish 30/30 runs across all three scenarios, yet 0/30 preserve full evidence (median recall for F: 85.94%, 93.75%, 68.75%; for S: 84.38%, 92.19%, 73.44%) because default summaries retain at most 8 fact/reference atoms.

### 16-step per-policy breakdown

Each row reports medians across all completed seeds for that policy (do not divide row medians to approximate paired metrics). **K** completes 0/30 seeds (median steps completed: 6, 11, 7). All other policies complete 30/30. On non-media workloads, B equals F.

| Scenario | Policy | Complete evidence | Normalized cost | Uncached input | Cached fraction | Summaries | Payload (B) |
|---|---|---:|---:|---:|---:|---:|---:|
| Long | F / B | 25/30 | 412,243.7 | 322,670 | 70.84% | 2 | 336,803.5 |
| Long | P | 30/30 | 351,375.1 | 238,787 | 81.24% | 1 | 336,803.5 |
| Long | S | 27/30 | 447,635.9 | 374,074.5 | 62.27% | 3 | 336,803.5 |
| Resume | F / B | 30/30 | 381,364.4 | 316,915.5 | 63.27% | 1 | 336,803.5 |
| Resume | P | 30/30 | 501,704.6 | 395,452.5 | 70.37% | 1 | 336,803.5 |
| Resume | S | 30/30 | 324,453.1 | 258,450 | 69.54% | 1 | 336,803.5 |
| Media | F | 27/30 | 412,901.5 | 317,449.5 | 72.97% | 2 | 53,055,543.5 |
| Media | P | 30/30 | 342,048.0 | 232,597 | 81.54% | 1 | 53,055,543.5 |
| Media | B | 0/30 | 143,694.1 | 15,522.5 | 98.75% | 0 | 4,194,304 |
| Media | S | 28/30 | 360,062.5 | 244,263 | 83.72% | 2 | 29,368,379 |

Paired median cost deltas for S vs. P: **+21.89%** (27 pairs), **−38.98%** (30 pairs), and **−5.20%** (28 pairs, CI crosses zero). On `media`, S vs. F across 26 eligible pairs cuts payload bytes by **−44.55%** and uncached input by **−22.08%**, raising final median recall from **43.75%** (first-pass) to **100%** via a median of 9 retrievals.

### Ablations and break-even

Single-factor ablations on S across seeds where F, S, and the ablated branch all preserve 100% evidence (positive = ablated S is more expensive):

| Ablation | Long | Resume | Media |
|---|---:|---:|---:|
| Ignore cache discount (`value_cache=False`) | +41.97% (24) | +33.95% (30) | +32.27% (16) |
| Ignore idle gap (`ignore_gap=True`) | 0.00% (24) | 0.00% (30) | 0.00% (26) |
| 1-step horizon (`horizon=1`) | −18.94% (24) | +63.88% (30) | −2.84% (5) |
| Disable local budget (`local=False`) | 0.00% (24) | 0.00% (30) | +18.01% (23) |
| Disable fetch (`fetch=False`) | 0.00% (24) | 0.00% (30) | 0 eligible |

On `resume`, S vs. F shifts from **−4.81%** (cache always alive) to **−17.79%** (default TTL) and **+0.86%** (shared summary cache domain). **Cache environment assumptions strongly shape results, while current ablations show no evidence that explicit idle-gap branching adds extra savings.**

In K vs. immediate-compaction M break-even forks at `r = 0.1`, 0/30 seeds reach break-even on `long` and `media` before capacity overflow (right-censored), while 30/30 reach break-even on `resume` (19/30 persistently at step 5). Setting `r = 0.5` makes 30/30 break even in all three scenarios.

## 3. Debugging and Holdout Tuning

On seed 17 of `long`, S reduced total input by 7.71% yet raised total cost by 12.03%:

| Policy | Compaction steps | Input tokens | Ordinary cost | Summary cost | Total cost |
|---|---|---:|---:|---:|---:|
| F | 3, 13 | 1,086,471 | 224,756.2 | 187,871.6 | 412,627.8 |
| S | 1, 9, 16 | 1,002,758 | 223,916.8 | 238,361.2 | 462,278.0 |
| D | 4, 15 | 1,193,526 | 232,184.2 | 202,826.6 | 435,010.8 |

Variant **D** (`forecast_at_capacity=True`) moves only the lookahead's internal fallback trigger from 80% to full capacity. Comparing D vs. S on original seeds `0–29` and unseen holdout seeds `30–59` (intersection where F, S, D all keep 100% evidence):

| 16-step scenario | Original D vs. S | Holdout D vs. S | Holdout 95% CI | Holdout complete F / S / D |
|---|---:|---:|---:|---:|
| Long | −6.40% (24) | **−6.66%** (26) | −11.56% to −4.14% | 28 / 27 / 27 |
| Resume | +43.27% (30) | **+42.30%** (30) | +35.25% to +46.34% | 30 / 30 / 30 |
| Media | −5.10% (25) | +11.23% (19) | −2.12% to +19.81% | 23 / 25 / 29 |

D remains opt-in because its `+42.30%` regression on `resume` outweighs its `−6.66%` gain on `long`.

## 4. Coding Agent Comparison

| System & evidence | Mechanism | Engineering trade-offs & scope |
|---|---|---|
| Codex [local traces] [public docs/source] | Links compaction calls and boundaries by `response_id`; [compact.rs](https://github.com/openai/codex/blob/main/codex-rs/core/src/compact.rs) rebuilds history | Snapshots, compaction calls, and ordinary calls must be separated; public `main` may differ from local builds |
| Claude Code [public docs] | [Auto-compaction & CLAUDE.md](https://code.claude.com/docs/en/how-claude-code-works); [cost guide](https://code.claude.com/docs/en/costs) filters oversized tool outputs | Early details may be lost; large tool results can refill compacted windows; live cache cost unmeasured here |
| Pi [public docs] | [Compaction spec](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/compaction.md) decouples reserve threshold from recent-retention budget | Reserve and retention tune independently; replay does not run Pi's model summary, branching, or overflow retries |
| ContextScope [offline simulation] | Block-level common-prefix, capacity, and evidence-retrieval counterfactuals | Does not intercept live agents or model server routing, KV tables, or real code-task accuracy |

**Upstream feedback assessment.** Cross-file guardian `raw_response_completed` ownership warrants a concise documentation clarification issue on `openai/codex` (distinct from [#47003](https://github.com/openai/codex/issues/47003) on compaction totals). Per [Codex contributing guidelines](https://github.com/openai/codex/blob/main/docs/contributing.md), evidence belongs in an Issue rather than an unsolicited PR.

## 5. Reproduction Commands

Run from the repository root with dependencies installed (use a fresh output directory on each run):

```powershell
python -m benchmarks.run --suite full --output results/reproduction
python -m benchmarks.compare results/reproduction/report.json > results/comparison-reproduction.json
python -m benchmarks.forecast > results/forecast-reproduction.json
python -m pytest -q
```

Optional local trace audit (keep outputs private and outside the repository):

```powershell
python -m contextscope analyze --input $traceRoot --before 2027-01-01
python -m benchmarks.performance --input $traceRoot --before 2027-01-01
```

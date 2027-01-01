# Forensic Verification · Compaction Call Attribution

[English](EVIDENCE.md) · [简体中文](zh-CN/EVIDENCE.md)

**[Observed on local Codex traces]** The figures below come from a read-only audit of local historical Codex rollouts used to finalize parsing and evaluation rules. They are not expected outputs of the synthetic benchmark fixture and do not represent all Codex users.

## Why a Correction Was Necessary

The first exploratory pass treated the nearest usage record immediately before each top-level `compacted` marker as the prior ordinary request. Joining `compacted.compaction_response_id` against `token_usage_record.response_id` showed that in **17 of 17** matched windows, that preceding record was the compaction call itself (**M**). The initial **33.2x** figure compared the compaction call against the post-compaction request and was retracted from ordinary before/after comparisons.

### Sample filtering

| Audit check | Observed count |
|---|---:|
| Historical rollouts dated strictly before `2027-01-01` | 310 files, 869,444,238 B |
| Top-level `compacted` markers | 43 |
| Markers carrying `compaction_response_id` | 27 |
| Compaction response IDs linked to a primary usage record | 27 |
| Markers carrying `latest_token_usage_record` snapshot | 40 |
| Snapshots matching the original usage record identically | 40 |
| Boundaries with non-review usage on both sides in the same file | 26 |
| Subset with same turn, known and identical model on both sides | 17 |
| Subset with an earlier ordinary candidate P verified by `response_id` | 17 windows, 7 threads |

These rows represent distinct audit views and cannot be subtracted directly to explain missingness. The remaining 9 two-sided windows lacked comparable model fields; 17 other boundaries lacked two-sided non-review records in the same file and are not interpreted as zero-cost compactions.

## Corrected P / M / R1 Triplets

Selected in file order within the same file, thread, turn, and known model, excluding `codex-auto-review` calls and verifying neither P nor R1 belongs to the compaction response ID set. Each column reports an independent median:

| Role | Input tokens | Cached fraction | Uncached input tokens |
|---|---:|---:|---:|
| P · pre-compaction ordinary candidate | 244,729 | 99.59% | 1,287 |
| M · compaction call itself | 245,507 | 99.90% | 347 |
| R1 · first post-compaction ordinary candidate | 23,078 | 50.78% | 11,535 |

R1 median input drops **90.57%** relative to P. Ratio of median uncached inputs is **8.96x** (`11,535 / 1,287`); median of pairwise ratios is **8.99x**. Uncached input increased in **16/17** windows and decreased in **1/17** (pairwise median delta **+10,244**). Aggregating by thread first gives positive medians in **6 of 7** threads.

| Uncached input sum | Tokens |
|---|---:|
| `ΣU(P)` | 454,608 |
| `ΣU(M)` | 18,653 |
| `ΣU(R1)` | 208,768 |
| `Σ[U(R1) − U(P)]` | −245,840 |

**One outlier reverses the sum.** The sole decreasing window fell from 432,654 to 8,228. We keep this long-tail sample and report both typical change and unweighted sums. Even after separating M, P cannot represent the counterfactual next request had compaction not occurred, so these deltas are not used to claim live billing savings or increases.

### Sanitized single-file numeric slice

Timestamps are zeroed relative to the first row; paths, raw IDs, and content are omitted. Line numbers are uncompressed file line indices:

| Role | Line | Relative time (ms) | Input | Cached input | Uncached input |
|---|---:|---:|---:|---:|---:|
| P | 381 | 0 | 449,777 | 446,336 | 3,441 |
| M | 385 | 163,304 | 453,234 | 453,120 | 114 |
| R1 | 397 | 171,145 | 25,103 | 13,568 | 11,535 |

Relative times reflect event timestamps only and cannot be interpreted as server inference latency. Unidentified internal calls may still affect ordinary candidate classification; the parser preserves role origins and missingness explicitly. Full experiment results appear in [Experiment Records](EXPERIMENTS.md).

## Additional Local Evidence Shaping Design

- **Cross-file overlap:** 2,377 of 10,514 primary usage responses also appeared in secondary `raw_response_completed` events with identical `input_tokens` and `cached_input_tokens`. The two streams cannot be summed naively.
- **Multimodal tail:** Across 7,770 tool return lines, 712 containing images or audio totaled 754,610,443 B out of 781,329,509 B (**96.58%**), measuring complete serialized JSONL records rather than decoded media payloads.
- **Idle gaps:** Across adjacent tasks, 162 pairs with `< 5 min` idle gap had median TTFT **3,314.5 ms** vs. **8,918.5 ms** for 46 pairs with `>= 30 min`. Because tasks, models, and runtime conditions were not randomized, these bins do not define a server cache TTL or predict latency changes under alternative policies.

## Public Mechanism References

**[Public docs / source analysis]** Codex's public [compact.rs](https://github.com/openai/codex/blob/main/codex-rs/core/src/compact.rs) implements history compaction and replacement, and the [OpenAI Compaction Guide](https://developers.openai.com/api/docs/guides/compaction/) notes that APIs may return opaque compaction items. Public `main` and API docs do not guarantee identical behavior across local builds; our attribution relies strictly on local `response_id` joins without decoding any encrypted content.

See [Architecture](ARCHITECTURE.md) and [Benchmark Protocol](BENCHMARK_DESIGN.md) for system design and evaluation rules.

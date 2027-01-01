# ContextScope

[English](README.md) · [简体中文](README.zh-CN.md)

**How many subsequent requests does it take for a context compaction to break even?**

ContextScope is an offline prompt-cache auditing and multimodal context-budget evaluation framework built on real long-horizon **OpenAI Codex CLI / Desktop** rollouts (`token_usage_record`, `compacted`, `raw_response_completed`, `codex-auto-review`). Its ingestion layer is decoupled through a `TraceAdapter` interface (`CodexAdapter`, `GenericJSONLAdapter`) with explicit capability declarations so the core ledger, payload profiler, and policy replay engine extend cleanly to other coding agents.

[Technical Report (ZH)](docs/TECHNICAL_REPORT.md) · [Experiments & Ablations (ZH)](docs/EXPERIMENTS.md) · [Architecture (ZH)](docs/ARCHITECTURE.md) · [Development Guide (ZH)](docs/DEVELOPMENT.md) · [Benchmark Protocol (ZH)](docs/BENCHMARK_DESIGN.md)

## Real Codex Rollout Findings

**[Observed on local Codex traces]** Across 310 local Codex rollout files (869 MB on disk, 1.11 GB uncompressed; 10,514 primary `token_usage_record` events and 2,629 secondary `raw_response_completed` events):

1. **Compaction shrinks total input by 90.57%, while uncached input jumps 8.96x.**
   Linking `compacted.compaction_response_id` to `token_usage_record.response_id` separates the pre-compaction ordinary request (**P**), the compaction call itself (**M**), and the first post-compaction request (**R1**). Comparing R1 against M instead of P inflates the apparent jump to 33.2x. Across 17 strictly matched windows (7 threads):

| Request position | Median input tokens | Median uncached input tokens | Median cached fraction |
|---|---:|---:|---:|
| Pre-compaction ordinary request (**P**) | 244,729 | 1,287 | 99.59% |
| Compaction call itself (**M**) | 245,507 | 347 | 99.90% |
| 1st request after compaction (**R1**) | 23,078 | 11,535 | 50.78% |
| 4th request after compaction (**R4**) | 29,439 | 1,150 | 95.66% |

Uncached input increased in **16/17** windows (pairwise median ratio **8.99x**, pairwise median delta **+10,244**). One long-tail outlier dropped from 432,654 to 8,228 and flipped the unweighted sum (−245,840). See [Evidence & Forensic Slice](docs/EVIDENCE.md) for the sanitized per-line breakdown and filtering rules.

2. **Cross-file guardian mirroring causes a 15.38% naive-sum bias.**
   2,377 of 2,629 secondary `raw_response_completed` events mirrored a primary `token_usage_record` in another rollout file with identical usage and no explicit `thread_id`. Deduplicating by `response_id` yields 10,766 unique responses (1,523,402,295 union input tokens vs. 234,254,741 overlapping tokens). This is a local log-accounting pitfall, not evidence of a billing error.

3. **9.16% of tool outputs account for 96.58% of serialized bytes.**
   Among 7,770 tool return records (781.3 MB total), 712 records containing images or audio account for 754.6 MB. The largest single tool output (22.17 MB) contains only 158 B of text and 6 `input_audio` objects (22.17 MB). Exact SHA-256 image-URL deduplication caps byte savings at 2.85% on the observed corpus; `CodexAdapter` and `PayloadProfiler` compute this ratio strictly in memory without exporting URLs or digests.

## 30-Second Quickstart

Requires Python 3.11+. Runs completely offline with zero API keys or private logs.

```bash
python -m pip install -e ".[test]"
python -m contextscope analyze --input benchmarks/expected/synthetic.jsonl
python -m benchmarks.run --suite quick --details --output results/demo
```

* The first command audits the synthetic fixture ([benchmarks/expected/synthetic.jsonl](benchmarks/expected/synthetic.jsonl)). Verify `audit.union_input == 5080` and `compaction.curve` uncached sums for `P`, `M`, and `R1` equal **100, 50, 200**.
* To run a non-Codex agent trace through the adapter interface, pass `--adapter generic`. Unsupported metrics (such as compaction windows or task TTFT) explicitly report `{"status": "unavailable", "reason": "adapter_unsupported"}` instead of silent zeros.
* The quick replay writes `report.json` to a new directory (`results/demo/`; pick a new name on re-runs).

## Controlled Policy Comparison (Offline Replay)

**[Offline simulation]** Real traces cannot show the counterfactual cost of *not* compacting at the same turn. ContextScope replays identical tool streams under five policies: keep-all (**K**), fixed 80% threshold (**F**), Pi-style reserve/keep-recent (**P**), byte-clip (**B**), and 4-step cost-lookahead + on-demand reference fetch (**S**).

Table below shows 16-step workloads across 30 seeds, computing `(S − F) / F` per seed and taking the median only over pairs where both policies finish with 100% required evidence intact (negative = S cheaper):

| Scenario | Eligible pairs (complete & lossless) | Tool payload bytes | Uncached input | Normalized cost | 95% bootstrap CI |
|---|---:|---:|---:|---:|---:|
| Interrupted resume | 30/30 | 0.00% | −21.58% | **−17.79%** | −19.89% to −16.14% |
| Media-heavy | 26/30 | −44.55% | −22.08% | **−8.49%** | −10.38% to −5.01% |
| Long toolchain | 24/30 | 0.00% | +14.86% | **+7.52%** | −9.96% to +9.41% |

**Scope & failure modes:**
* **End-of-horizon over-compaction:** On seed 17 of `long`, S cuts total input by 7.71% yet raises normalized cost by 12.03% because it triggers a final summary at step 16 right before termination. Delaying the lookahead fallback (`forecast_at_capacity=True`) saves 6.66% on held-out `long` seeds (30–59) but increases `interrupted` cost by 42.30%, so it remains an opt-in ablation.
* **Long-horizon evidence cap:** At 64 steps, neither F nor S preserves 100% evidence across any seed under the default 8-atom summary budget, so cost deltas are intentionally withheld.
* **No online claims:** Bytes, tokens, cache survival, and cost weights are explicit simulation parameters; evidence recall is a proxy, not live billing or coding task pass rate.

## Architecture

```mermaid
flowchart LR
    A["Local Agent Traces<br/>(Codex JSONL / .zst or Generic JSONL)"] --> B["TraceAdapter + Capabilities<br/>(CodexAdapter / GenericJSONLAdapter)"]
    B --> C["Closed-Schema Privacy Gate<br/>(in-memory ID & SHA-256 maps)"]
    C --> D["Ledger Reconciliation<br/>(dedup, role attribution, conflict isolation)"]
    D --> E["Window, Idle & Payload Profilers<br/>(explicit 'unavailable' if unsupported)"]
    E --> F["Observed Audit JSON"]
    G["Synthetic Workloads<br/>(fact-tagged blocks)"] --> H["Policy & Prefix-Cache Replay<br/>(K / F / P / B / S)"]
    H --> I["Paired Cost, Break-Even & Ablation Reports"]
```

* **Adapter decoupling ([contextscope/adapters/](contextscope/adapters/))**: `TraceAdapter` separates agent log discovery and field projection from core analytics. Adding a new agent requires implementing `discover`, `reset_file`, `project`, and declaring `Capabilities` plus contract tests ([tests/test_adapters.py](tests/test_adapters.py)).
* **Fail-closed privacy ([contextscope/privacy.py](contextscope/privacy.py), [contextscope/local.py](contextscope/local.py))**: Streaming Zstandard frame verification, line/file byte caps, symlink/reparse-point rejection, and closed integer-only event schemas. Raw text, paths, URLs, and IDs never leave the projection boundary.
* **Core accounting & simulation ([contextscope/ledger.py](contextscope/ledger.py), [contextscope/observe.py](contextscope/observe.py), [contextscope/sim.py](contextscope/sim.py))**: Separates primary vs. secondary streams, isolates conflicting response records, and accounts separately for ordinary inference, summary generation, and evidence retrieval.

## Reproducing Full Benchmarks & Checks

The full suite covers 15 configurations × 14 scenario/length combinations × 30 seeds (**6,300 runs**):

```bash
python -m pytest -q
python -m mypy --strict contextscope benchmarks tests tools
python -m benchmarks.run --suite full --output results/benchmark-v1
python -m benchmarks.compare results/benchmark-v1/report.json > results/benchmark-v1/paired.json
python -m benchmarks.forecast > results/benchmark-v1/forecast.json
```

## Analyzing Your Own Local Traces

Point `--input` to a `.jsonl`, `.jsonl.zst`, or directory of Codex `rollout-*` files (read-only; defaults to in-memory sanitization and aggregate JSON output):

```bash
contextscope analyze --input /path/to/codex/sessions --before 2027-01-01
```

**Never commit real traces, anonymous `.events.jsonl` projections, or private summaries.** Run `python tools/check_release.py --staged` before committing to scan staged files against the privacy allowlist.

## License

[MIT](LICENSE)

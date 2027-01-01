# ContextScope Local Development & Verification

[English](DEVELOPMENT.md) · [简体中文](zh-CN/DEVELOPMENT.md)

Requires Python 3.11+. Run inside a virtual environment from the repository root. After installation, tests, synthetic analysis, and benchmark replays run completely offline with zero API keys or network calls.

```bash
python -m pip install -e ".[test]"
python -m pytest -q
python -m contextscope analyze --input benchmarks/expected/synthetic.jsonl
python -m benchmarks.run --suite quick --output results/quick
```

The `contextscope` console script is equivalent to `python -m contextscope`. `analyze` writes JSON to stdout; `benchmarks.run` prints a summary table to stderr and writes `report.json` to a **new** directory when `--output` is given (omit `--output` to emit JSON to stdout). Strict developer checks:

```bash
python -m mypy --strict contextscope benchmarks tests tools
python -m black --check contextscope benchmarks tests tools
python tools/check_release.py
```

## 1. Verifying Observed Accounting

The [synthetic fixture](../benchmarks/expected/synthetic.jsonl) includes one cross-stream mirrored review response and one compaction carrying a usage snapshot. Expected outputs: `audit.union_input == 5080`, and `compaction.curve` uncached sums for `P`, `M`, and `R1` equal **100, 50, 200**. While `analyze` tags its output `observed` (describing the provided input), synthetic inputs must never be interpreted as real user traces; `benchmarks.run` tags its fixture check `synthetic_measured`.

| Output key | Meaning |
|---|---|
| `audit` | Primary ledger deduplicated by `response_id`, secondary stream kept separate; reports missing IDs, duplicates, conflicts, and review share |
| `compaction.curve` | Pre-compaction ordinary candidate `P`, compaction call `M`, and recovery requests `R1`–`R4` |
| `compaction.complete` | Subset of windows tracked all the way through `R4` (compare against `curve` to check attrition) |
| `compaction.uncached_change` | Paired delta `U(R1) − U(P)`; reports median, sum, direction counts, and thread-level sensitivity |
| `idle` | Adjacent-task idle-gap bins (`<5m`, `5-30m`, `>=30m`) plus 100k prior-input bands (top band merges `>=300k`) |
| `payload` | Uncompressed JSONL line bytes across all tool outputs; records with both image and audio count once; `image_dedup_byte_fraction` reports in-memory SHA-256 exact dedup ceiling |
| `capabilities` | Explicit capability flags declared by the active adapter; unsupported analyses (e.g., `compaction` and `idle` under `--adapter generic`) return `{"status": "unavailable", "reason": "adapter_unsupported"}` |

## 2. Analyzing Local Private Traces

`--input` accepts a single `.jsonl`, `.jsonl.zst`, or directory containing `rollout-*.jsonl` / `rollout-*.jsonl.zst` files (read-only regular files only). Under directory mode, `--before YYYY-MM-DD` filters rollout creation dates strictly before the cutoff. Concurrent file mutation, malformed JSON, line/file size limit overflow, or truncated Zstandard frames abort fail-closed.

When exporting anonymous `.events.jsonl` files for local study, the destination directory must already exist, reside outside both the source tree and any Git/Python project tree, support hard links, and not overwrite an existing file. If you only need aggregate statistics, run `analyze` directly.

```bash
contextscope analyze --input <traces> --before 2027-01-01
contextscope analyze --adapter generic --input <generic-jsonl>
contextscope sanitize --input <traces> --sample-groups 1 --seed 17 --output <private>/sample.events.jsonl
contextscope privacy-check --input <private>/sample.events.jsonl
contextscope analyze --projected --input <private>/sample.events.jsonl
```

Group sampling reads the full batch of anonymous events and samples connected `(thread, parent)` families so branches stay intact. Default limits: **64 MiB** per line, **2 GiB** uncompressed per file, **2,000,000** events per batch (tunable via `--line-mib` and `--file-mib`).

Publish only independently constructed synthetic fixtures. Never commit local projections or redirected private JSON reports, because timing and length distributions can remain identifying. Run `python tools/check_release.py --staged` before every commit to scan the actual Git index against the privacy allowlist.

## 3. Offline Replay & Ablations

```bash
python -m benchmarks.run --suite quick --details --output results/detail
python -m benchmarks.run --suite full --output results/full
python -m benchmarks.performance
```

The quick suite runs all four scenarios on seed 17. The full suite scans lengths, seeds, and single-factor ablations per [benchmarks/scenarios/default.json](../benchmarks/scenarios/default.json). Passing `--details` embeds per-step action traces (large for the full suite). `benchmarks.performance` defaults to the synthetic fixture: 1 warm-up pass, 5 timed passes reporting median wall time and throughput, plus a separate `tracemalloc` peak Python allocation pass.

- Policies: **K** (keep all), **F** (80% fixed threshold), **P** (Pi-style reserve/keep-recent rule; never labeled live Pi performance), **B** (F + byte clipping), **S** (4-step lookahead + retrievable references), and auxiliary **M** (compact once at step 1).
- `summary[].relative` reports the median `(S − F) / F` over lossless eligible pairs only; always inspect `eligible`, `coverage`, `feasible`, and `complete` alongside cost deltas.
- `cases[].payback` compares K and M over their common feasible prefix, reporting first break-even, persistent break-even, right-censoring, and failure reasons.
- Synthetic facts sit at the tail of tool blocks to stress-test truncation; evidence recall measures retrievability only and does not extrapolate to real visual semantics or coding-task pass rate.

See [Architecture](ARCHITECTURE.md) and [Benchmark Protocol](BENCHMARK_DESIGN.md) for full design specifications.

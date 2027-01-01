# ContextScope Architecture

[English](ARCHITECTURE.md) · [简体中文](zh-CN/ARCHITECTURE.md)

ContextScope investigates one core question: given a sequence of tool outputs and downstream queries, when should a coding agent keep history, locally bound tool payloads, or trigger global compaction to minimize cumulative multi-request cost without dropping required evidence?

The package exposes a Python CLI and library API. It uses real **OpenAI Codex** JSONL / Zstandard rollouts as its primary empirical substrate, while decoupling log ingestion from core analytics through `contextscope/adapters/` (`TraceAdapter` protocol + `Capabilities` declarations, shipping with `CodexAdapter` and `GenericJSONLAdapter`). All analysis runs strictly offline without proxying requests, writing client config, or calling model APIs. See [Benchmark Protocol](BENCHMARK_DESIGN.md) and [Evidence & Forensic Slice](EVIDENCE.md) for methodology details.

## 1. Two Data Paths

```mermaid
flowchart TD
    R["Local trace files (read-only)"] --> S["TraceAdapter + streaming whitelist projection"]
    S --> G["Privacy gate (reject unknown fields)"]
    G --> L["Anonymous closed-schema event stream"]
    L --> C["C · Dedup, role attribution & turn linking"]
    C --> A["A · Cache & compaction windows"]
    C --> B["B · Multimodal payload & image dedup profiling"]
    A --> O["Observed audit report"]
    B --> O
    F["Independent synthetic workloads"] --> T["Ordered blocks + fact tags"]
    T --> P["Budget & compaction policies"]
    P --> M["Prefix, capacity & cost replay"]
    M --> E["Paired comparison & ablation reports"]
    F --> S
```

Synthetic workloads generate content blocks, ground-truth audit fixtures, and evaluation tags from one source, while policies only see blocks that have arrived. Real traces lack full server prefixes and counterfactual trajectories, so they enter the observational path only. Public reproduction requires zero private files.

## 2. Components & Contracts

| Stage | Module / Interface | Input → Output | Enforced invariants |
|---|---|---|---|
| 1 | `TraceAdapter` (`CodexAdapter` / `GenericJSONLAdapter`), `sanitize(source, limits, adapter=...)`, `privacy_check(stream)` | Read-only byte stream → typed anonymous `Event`s | Closed scalar schema; in-memory ID & SHA-256 maps; zero raw text, paths, or URLs leave projection |
| 2 | `Ledger.reconcile` | `Event` stream → reconciled usage ledger & audit counts | Handles out-of-order links, duplicates, missing IDs, and cross-file splits |
| 3 | `WindowBuilder.build`, `idle_report` | Reconciled ledger → compaction triplets, idle bins, recovery curves | Strict matching only; returns `{"status": "unavailable", "reason": "adapter_unsupported"}` if capability is absent |
| 4 | `PayloadProfiler.measure`, `limit` | Local tool results or synthetic blocks → byte quantiles, image dedup ceiling, or bounded blocks | Never converts raw JSONL bytes directly into visual tokens |
| 5 | `decide`, `charge`, `replay`, `break_even` | Visible decision state → action, forecast, itemized charges | Policies cannot inspect future queries, answer keys, or rival cache states |
| 6 | `benchmarks.run`, `benchmarks.compare`, `benchmarks.forecast` | Matched runs → CLI table & versioned JSON | Explicitly reports evidence class, denominators, exclusion reasons, and undefined items |

Adding a new coding agent only requires implementing `TraceAdapter` (`discover`, `reset_file`, `project`), declaring `Capabilities` (`reliable_response_id`, `cache_usage`, `compaction_markers`, `task_timing`, `tool_payloads`), and passing the adapter contract suite ([tests/test_adapters.py](../tests/test_adapters.py)). Missing capabilities report `unavailable` rather than silent zeros. Core modules have zero CLI dependency.

## 3. Raw Data & Privacy Boundary

**Aggregate statistics are the default output.** Optional `.events.jsonl` projections are strictly for local study and must target a new file outside both the source tree and any Git/Python project tree.

- Accepts only explicit regular `.jsonl` / `.jsonl.zst` files or directories matching adapter discovery rules. Rejects symlinks, Windows reparse points, non-regular files, and databases. Verifies file size, mtime, and inode before and after reading; concurrent mutations abort fail-closed.
- Streaming Zstandard decompression validates frame and block envelopes before decoding. Default caps: **64 MiB** per line, **2 GiB** uncompressed per file, **2,000,000** events per batch. Errors emit fixed codes and numeric coordinates only.
- Raw text, commands, arguments, images, audio, summaries, encrypted items, absolute timestamps, filesystem paths, account IDs, and raw UUIDs never exit the projection boundary. Image URL exact-hash deduplication uses in-memory SHA-256 digests that are discarded at batch end.
- Within one batch, threads, turns, calls, responses, and parent threads map to sequential integers, and timestamps become batch-relative milliseconds. Mappings are never persisted. Group sampling selects connected thread families rather than random lines.
- `privacy_check` enforces exact key sets, enums, integer ranges, and dedup bounds (`dup_images <= images`, `dup_image_bytes <= image_bytes`). `tools/check_release.py` scans worktree or staged Git index files against a strict allowlist and PII/secret regexes.

## 4. Event Model & Accounting Rules

Every `Event` shares `schema, kind, file, line, ms, thread, turn` plus typed nullable/integer payload fields (`response, model, review, inp, cached, written, out, parent, boundary, snapshot, ttft, duration, call, tool, size, text, images, audio, image_bytes, audio_bytes, dup_images, dup_image_bytes`).

**Two-pass attribution:** Pass 1 projects minimal events and reference indices; Pass 2 reconciles response identity, roles, and strict windows.

1. Primary accounting uses `token_usage_record.usage`, deduplicated by anonymous `response_id`. Conflicting thread, model, turn, or non-null usage fields isolate the group and increment `conflicts`. Missing IDs are counted separately. Cumulative `token_count` records are never summed.
2. Secondary `raw_response_completed` events join by `response_id`; unmatched secondary records remain in a separate view and never silently merge into primary totals. Roles (`ordinary`, `compact`, `review`, `review_compact`, `unknown`) stay separated.
3. Top-level `compacted` marks the boundary; `compaction_response_id` resolves the compaction call itself so summary cost is accounted independently from ordinary calls. `latest_token_usage_record` is verified as a snapshot only and never double-counted.
4. Tasks link by `(thread, turn)` and tool calls pair by `(thread, call_id)`. Inherited file references never duplicate ancestor usage; unresolved parents increment `missing_parents`. Strict compaction windows stay within a single file.
5. Every accepted usage record satisfies `0 <= cached_input_tokens <= input_tokens`; invalid rows become barrier events so windows never bridge corrupt intervals.

## 5. Coordination Between Cache & Payload Layers

In observed traces, `PayloadProfiler` reports total return bytes, text UTF-8 bytes, image/audio URL bytes, object counts, tail quantiles, and exact SHA-256 image-dedup byte savings (`image_dedup_byte_fraction`).

In synthetic replay, each block carries a stable key, version, byte size, simulated token count, fact set, reference handles, and pin flag. Local payload policies may replace oversized tool outputs with compact retrievable references (`ref`); subsequent retrieval incurs an explicit `fetch` charge. Rewriting older blocks invalidates downstream reusable prefixes, so the controller evaluates `keep`, `ref`, `compact`, and `ref+compact` at the same decision point while preserving pinned system prefixes and indivisible call/result pairs.

Outputs explicitly label `observed`, `synthetic_measured`, and `simulated` evidence.

## 6. Current Scope

ContextScope does not perform live request interception, online prompt rewriting, cloud uploads, media transcoding, or vision-model inference, and never equates synthetic evidence recall with real coding-task pass rate. See [Development Guide](DEVELOPMENT.md) and [Experiment Records](EXPERIMENTS.md) for verification and results.

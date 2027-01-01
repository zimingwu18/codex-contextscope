# Auditing Codex Context Compaction: Why a 90% Smaller Prompt Cost 9x More Uncached Tokens

[English](TECHNICAL_REPORT.md) · [简体中文](zh-CN/TECHNICAL_REPORT.md)

While using OpenAI Codex on long coding sessions (reading files, editing, running test loops), I kept wondering whether automatic context compaction actually saved tokens once prompt caching was factored in. Compaction shrinks the prompt, sure, but it also rewrites the prefix that the cache was hitting.

To find out, I wrote a small offline parser for my own local Codex rollout files (310 files, 869 MB compressed on disk) and then built a deterministic replay harness to test alternative policies on the same tool stream. Along the way, three separate bugs in my own first-pass parser completely distorted the numbers. This write-up walks through what actually happened in the traces, what broke in the parser, and where a lookahead policy still gets tripped up in simulation.

## 1. The 33.2x Bug at Line 385

My first script looked for every top-level `compacted` event (43 across the 310 files), grabbed the nearest `token_usage_record` right before and right after it, and compared their uncached input tokens (`input_tokens - cached_input_tokens`). That first pass reported a **33.2x** jump in uncached tokens after compaction.

That felt suspiciously high, so I opened one of the raw JSONL files around a compaction boundary. Below are four lines from that file (uncompressed line numbers, timestamps zeroed to line 381, raw IDs redacted to whether `response_id` matches line 386's `compaction_response_id`):

```text
line  timestamp Δms  type                input_tokens  cached_input_tokens  matches compaction_id
 381              0  token_usage_record       449777               446336   no
 385         163304  token_usage_record       453234               453120   yes
 386         163315  compacted                     -                    -   -
 397         171145  token_usage_record        25103                13568   no
```

Line 385 happened 11 ms before the `compacted` marker, and its `response_id` matched `compaction_response_id`. It was not the previous ordinary turn; it was the compaction request itself, which hit almost the entire cached prefix and had only **114** uncached input tokens. Using it as the denominator made the jump look much larger than it really was.

Stepping back one ordinary turn in the same session gives line 381 (**3,441** uncached tokens), while the first turn after compaction at line 397 had **11,535** uncached tokens. (Note that timestamp deltas here only tell us log write order, not server latency.)

Once I switched the parser to join `compaction_response_id` against `response_id` first, I split each window into a triplet:

- **P**: the last ordinary request before compaction
- **M**: the compaction call itself
- **R1..R4**: the subsequent ordinary requests in the same file, thread, turn, and model

Out of 43 `compacted` markers, 16 had no usable `compaction_response_id`, 9 had missing or mismatched models across neighbors, and 1 belonged to an auto-review thread. That left **17 clean windows** across 7 threads. In all 17 of them, my v1 script had mistakenly used M as the baseline. Every exclusion count is kept in [observe.py](../contextscope/observe.py).

| Position | Median input tokens | Median uncached input | Median cached share |
|---|---:|---:|---:|
| P (prior ordinary) | 244,729 | 1,287 | 99.59% |
| M (compaction call) | 245,507 | 347 | 99.90% |
| R1 (1st after compaction) | 23,078 | 11,535 | 50.78% |
| R2 | 24,060 | 3,010 | 87.41% |
| R3 | 26,211 | 1,672 | 94.92% |
| R4 | 29,439 | 1,150 | 95.66% |

The old 33.2x was `11,535 / 347` (R1 over M). Comparing R1 against P gives **8.96x** (`11,535 / 1,287`), and the median of pairwise ratios is **8.99x**. Total input drops **90.57%**, cached share drops from 99.59% to 50.78%, and it takes about four ordinary requests for uncached input to settle back near pre-compaction levels.

### Medians and sums disagree

Uncached input went up in **16 of 17** windows (pairwise median delta **+10,244**). As a sanity check, I paired each window with a nearby uncompacted turn in the same file, turn, and model whose prior input was within ±10%; 15/17 matched, with a median delta of **−260**. Dropping any single thread leaves the compacted median delta between **+9,326** and **+10,696**.

If you sum instead of taking medians, the sign flips completely: `ΣU(P) = 454,608` vs. `ΣU(R1) = 208,768` (**−245,840**). That comes from one single window where uncached input fell from 432,654 to 8,228. Keeping both numbers matters, because a single outlier can hide what happens in 16 out of 17 cases.

Even with M separated out (M itself spent another 18,653 uncached input tokens across the 17 windows), observational logs cannot tell us what the next turn would have cost if compaction had not fired. P happened before the decision, not in place of the counterfactual next turn.

## 2. Two Other Traps in the Rollout Logs

### Cross-file guardian events looked like 2,377 conflicts

When I plugged the full 310-file snapshot into the strict ledger, it immediately flagged **2,377 conflicts**. Inspecting the raw JSON showed that every single one involved a `token_usage_record` in one rollout file and an `event_msg.raw_response_completed` with guardian metadata in another file, sharing the same `response_id` and identical `usage` fields. The secondary event simply had no explicit `thread_id`, and my parser had defaulted it to the enclosing file's thread, inventing a mismatch.

The fix in [codex.py](../contextscope/adapters/codex.py) was one line: leave unknown secondary origins as `0` instead of inheriting the observer file's thread:

```python
thread = self.ref("thread", p.get("thread_id")) or (self.thread if primary else 0)
```

[ledger.py](../contextscope/ledger.py) still flags real conflicts whenever two explicit thread IDs or usage values disagree, and counts a response that is both auto-review and compaction only once.

| Stream | Responses | Input tokens |
|---|---:|---:|
| Primary `token_usage_record` | 10,514 | 1,506,902,754 |
| Secondary `raw_response_completed` | 2,629 | 250,754,282 |
| Exact overlap by `response_id` | 2,377 | 234,254,741 |
| Deduplicated union | 10,766 | 1,523,402,295 |

Summing both streams without deduplicating by `response_id` overcounts total input by **15.38%**. Another 252 secondary events had no matching primary record in this snapshot and are reported separately. This is purely a local log-parsing gotcha, not evidence of duplicate billing.

### A 22 MB tool output that had 158 bytes of text

Looking at tool return sizes, the single largest line in the corpus was **22,172,881 B**. I assumed it was a massive stdout dump or screenshot, but it had only **158 B** of text and 6 `input_audio` entries whose `audio_url` fields took up **22,170,380 B**.

Across all 7,770 tool return lines (781,329,509 B uncompressed), 712 lines containing images or audio (**9.16%**) accounted for 754,610,443 B (**96.58%**). Checking exact SHA-256 duplicates across image URLs saved only **2.85%** of image-URL bytes ([codex.py](../contextscope/adapters/codex.py) and [observe.py](../contextscope/observe.py) compute `image_dedup_byte_fraction` in memory so raw URLs and hashes never leave the parser).

In practice, this means a text-length cap misses the tail completely, exact image hashing barely moves the needle, and JSONL line bytes should never be treated as equivalent to visual tokens or HTTP payload size.

## 3. How Codex, Claude Code, and Pi Handle History

Before building a simulator, I checked public docs and source for how existing coding agents structure compaction (I only have local traces for Codex; Claude Code and Pi numbers were not measured live):

| Agent | Trigger | What it keeps | Notes for benchmarking |
|---|---|---|---|
| [Codex (`compact.rs`)](https://github.com/openai/codex/blob/main/codex-rs/core/src/compact.rs) | Runs a compaction call to rebuild history | Follow-up context built around summary; [API compaction items](https://developers.openai.com/api/docs/guides/compaction/) can be opaque | Need to separate ordinary calls, compaction calls, and snapshots; server prefixes are invisible in logs |
| [Claude Code](https://code.claude.com/docs/en/how-claude-code-works) | Auto-compacts near limit or on manual `/compact` | Persistent instructions in `CLAUDE.md`; [pre-filtering large tool outputs](https://code.claude.com/docs/en/costs) | Filtering oversized outputs at source is separate from later summarization |
| [Pi](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/compaction.md) | Triggers at `window - reserve` | Walks backward to fill a recent-token budget, summarizing older items | Decoupling reserve threshold from recent-retention budget is a clean baseline |

I added a Pi-style reference policy (**P**) to the simulator with a 16,384-token reserve and a 20,000-token recent-retention target. It models only the trigger and split rule, not Pi's actual summarizer or retry logic.

One more thing from the local traces before leaving observational data: across adjacent tasks in the same thread, 162 pairs with under 5 minutes of idle time had a median TTFT of **3,314.5 ms** (99.72% cached), while 46 pairs idle for at least 30 minutes had a median TTFT of **8,918.5 ms** (9.60% cached). Restricting to `(thread, model)` pairs that appeared in both buckets barely changed the medians (**3,301 ms** vs. **9,067 ms**). Per [OpenAI's prompt caching docs](https://developers.openai.com/api/docs/guides/prompt-caching/), routing, load, and network conditions are all mixed in here, so I treat 30 minutes as a descriptive bucket rather than a known server TTL.

## 4. Counterfactual Replay on Synthetic Workloads

To compare policies fairly without leaking real prompt behavior across branches, [sim.py](../contextscope/sim.py) feeds the exact same sequence of synthetic tool outputs and fact queries to every policy. Policies only see blocks that have already arrived, never future queries or remaining task length.

### Prefix cache and break-even model

For each call, the simulator walks the previous and current block lists from index 0 to compute longest common prefix `L`, then quantizes to `grain` when cache is alive:

```python
common = prefix(previous, current)
alive = c.ttl is None or gap < c.ttl
h = (common // c.grain) * c.grain if alive else 0
```

Normalized per-call cost and break-even gain are:

```text
C = (I - H) + r * H + w * O
G(n) = cumulative_cost(keep_all) - cumulative_cost(compact_once_at_start)
```

Defaults: `r = 0.1`, `w = 3`, `grain = 128`, with summary calls using a separate cache domain from ordinary calls. If either branch overflows capacity before `G(n) >= 0`, the comparison stops and is marked right-censored rather than padded with zeros.

On 16-step defaults, 0/30 seeds break even in `long` and `media` before overflow, whereas 30/30 break even in `resume` (19/30 reach persistent break-even by step 5). Raising `r` from `0.1` to `0.5` makes all 30/30 seeds break even in every scenario: when cached reads are cheap, keeping a long stable prefix beats compacting for much longer than you might expect.

### Gating cost comparisons on evidence retention

Policy **S** evaluates `keep`, `ref` (replace oversized tool output with a retrievable handle), `compact`, and `ref+compact` after each tool call using a 4-step lookahead based on the median of the last 4 tool sizes. Baseline **F** simply compacts whenever projected input crosses 80% of available capacity.

To prevent a lossy policy from "winning" by throwing away needed facts, I only compute `(S - F) / F` on seeds where both policies finish with 100% of required facts retrievable (16 steps, 30 seeds, 95% bootstrap CI over 2,000 resamples):

| 16-step scenario | Eligible pairs | Payload bytes | Uncached input | Normalized cost | 95% CI |
|---|---:|---:|---:|---:|---:|
| Long toolchain | 24/30 | 0.00% | +14.86% | +7.52% | −9.96% to +9.41% |
| Interrupted resume | 30/30 | 0.00% | −21.58% | **−17.79%** | −19.89% to −16.14% |
| Media-heavy | 26/30 | −44.55% | −22.08% | **−8.49%** | −10.38% to −5.01% |

Comparing S against Pi-style **P** instead of F flips the `long` story even harder: S is **+21.89%** more expensive than P across 27 eligible pairs. Meanwhile, on `media`, naive byte-clipping (**B**) hits **98.75%** median cached share with **0%** evidence recall because the generator places facts at the tail of oversized media blocks. S has only **43.75%** median first-pass recall, does a median of **9** retrievals to reach **100%** final recall, and still loses evidence on 2/30 seeds.

At **64 steps**, both F and S complete all 30 seeds, yet **0/30** preserve all required facts under the default 8-atom summary cap (media recall falls to 68.75% for F and 73.44% for S). Because neither policy meets the quality bar, no cost savings are reported at 64 steps.

### Why S lost on seed 17 (and why my fix backfired)

On seed 17 of `long`, S used **7.71%** fewer total input tokens than F yet cost **12.03%** more. Dumping the per-step actions made the cause obvious:

| Policy | Compaction steps | Total input | Uncached input | Ordinary cost | Summary cost | Total cost |
|---|---|---:|---:|---:|---:|---:|
| Fixed threshold F | 3, 13 | 1,086,471 | 324,103 | 224,756.2 | 187,871.6 | 412,627.8 |
| Joint policy S | 1, 9, 16 | 1,002,758 | 385,158 | 223,916.8 | 238,361.2 | 462,278.0 |
| Delayed fallback D | 4, 15 | 1,193,526 | 337,078 | 232,184.2 | 202,826.6 | 435,010.8 |

S saved 839.4 on ordinary calls and spent 50,489.6 extra on summaries because it ran a third compaction at step 16, right before the task ended. Inside the 4-step lookahead, the `keep` candidate assumed a future summary would trigger as soon as projected input passed 80% capacity, making "compact now" look cheaper even though the task never lived long enough to pay for that future summary.

I tested a single-line tweak (**D**, `forecast_at_capacity=True`) that only triggers the lookahead's internal fallback at full capacity instead of 80%. On unseen holdout seeds **30–59**:

| 16-step scenario | Eligible F/S/D | D vs. S cost delta | 95% CI |
|---|---:|---:|---:|
| Long toolchain | 26/30 | **−6.66%** | −11.56% to −4.14% |
| Interrupted resume | 30/30 | **+42.30%** | +35.25% to +46.34% |
| Media-heavy | 19/30 | +11.23% | −2.12% to +19.81% |

It helped `long` by 6.66% and blew up `resume` by 42.30%, so I kept it as an opt-in flag instead of changing the default.

### One more surprise from the ablations

Initially I assumed the −17.79% win on `resume` came from S reading the idle gap. Running the ablations proved that wrong: setting `ignore_gap=True` changed **0 of 30** `resume` pairs (**0.00%** cost difference). What actually drove the result was the lookahead horizon and cache-domain setup: shrinking the horizon to 1 step increased median cost by **+63.88%**, and sharing the cache domain between summary and ordinary calls flipped S vs. F from **−17.79%** to **+0.86%**.

Full reproduction commands are in [EXPERIMENTS.md](EXPERIMENTS.md). To inspect seed 17's step trace directly:

```bash
python -m benchmarks.run --suite quick --details --output results/trace-demo
```

## 5. What I'd Watch Out for Next Time

- **Join on response IDs before computing any ratio.** Without `response_id` attribution, it is way too easy to treat a compaction call as an ordinary turn (turning 8.96x into 33.2x) or double-count mirrored observer events (+15.38%).
- **Budget for the last turn.** Any lookahead policy that doesn't know when a session will end can easily waste an entire summary right before exit, and tweaks that fix steady-state chains can hurt post-idle resumes badly.
- **Don't report cost without a recall floor.** Synthetic fact recall caught the 64-step summary bottleneck and the 0%-recall byte-clipping trap, though it is still only a proxy. The real next step would be replaying compaction boundaries on actual repo tasks graded by unit tests before trusting any policy online.

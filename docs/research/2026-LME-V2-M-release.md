# LongMemEval-V2 Phase M Release Candidate

Date: 2026-12-01 Asia/Shanghai

Status: **release candidate, not final acceptance**

> This report now includes the user-requested full-route 20+20 run. The
> earlier lexical-only independent12 evaluation is retained below as
> historical context, not as the current release profile.

## Current Full-Route Scope

The current product and benchmark path uses all six routes:

```text
memory_fts
evidence_event_fts
evidence_element_fts
semantic_memory
semantic_evidence
semantic_element
```

Semantic representation identity:

```text
provider: openai_compatible
model: text-embedding-v4
dimensions: 1024
representation: v1
```

The run used the same reader settings as the historical candidate:

```text
model: deepseek-v4.1-flash
temperature: 0
top-p: 0.95
top-k: 20
reader thinking: enabled
max completion tokens: 8192
memory context max: 200000
memory config: bench/configs/lme_mneme.json
```

No route ablation or route comparison was run for this request. The purpose was
to measure the complete default pipeline.

## Current Slices

Both slices are text-only and use the complete source questions, haystack, and
trajectory pool before deterministic domain filtering:

| Domain | Slice | Questions | Trajectories | Seed |
|---|---|---:|---:|---|
| enterprise | `gradus-text-m-full20-enterprise` | 20 | 100 | `gradus-lme-v2-2026-m-full20-enterprise` |
| web | `gradus-text-m-full20-web` | 20 | 100 | `gradus-lme-v2-2026-m-full20-web` |

The slices contain domain-specific question types in their natural proportions;
the generator did not add domain branches or answer-specific filters.

## Current Results

| Domain | Correct | Accuracy | Non-abstention | Abstention | UNKNOWN |
|---|---:|---:|---:|---:|---:|
| enterprise | 11/20 | 55.0% | 10/15 | 1/5 | 4 |
| web | 16/20 | 80.0% | 14/15 | 2/5 | 1 |
| **total** | **27/40** | **67.5%** | **24/30** | **3/10** | **5** |

Cost and latency:

| Domain | Prompt tokens | Completion tokens | Total tokens | Context truncations | Reader skips |
|---|---:|---:|---:|---:|---:|
| enterprise | 52,185 | 24,257 | 76,442 | 0 | 0 |
| web | 46,045 | 31,605 | 77,650 | 0 | 0 |
| **total** | **98,230** | **55,862** | **154,092** | **0** | **0** |

| Domain | Avg query seconds | p50 | p95 | Total query seconds |
|---|---:|---:|---:|---:|
| enterprise | 135.41 | 106.92 | 333.10 | 2,708.19 |
| web | 142.80 | 139.29 | 248.29 | 2,856.10 |

## Current Route Evidence

All six routes produced hits. Counts below are hit occurrences in retrieval
traces, not question-level correctness.

| Route | Enterprise | Web |
|---|---:|---:|
| `memory_fts` | 133 | 166 |
| `evidence_event_fts` | 953 | 1,323 |
| `evidence_element_fts` | 321 | 432 |
| `semantic_memory` | 525 | 474 |
| `semantic_evidence` | 1,698 | 2,053 |
| `semantic_element` | 318 | 522 |

Route combinations:

| Combination | Enterprise | Web |
|---|---:|---:|
| lexical only | 247 | 209 |
| semantic only | 1,398 | 1,269 |
| dual route | 853 | 1,297 |
| unattributed | 2 | 4 |

There were bounded semantic timeouts, but lexical retrieval remained available:

```text
enterprise: semantic_evidence unavailable 1, semantic_element unavailable 2
web:        semantic_evidence timeout 4, semantic_element timeout 5
```

## Current Failure Questions

Enterprise failures:

```text
109b334c  dynamic-environment-abs
11cc7ac2  dynamic-environment-abs
229675cd  static-environment
3daef058  static-environment-abs
73b6738b  static-environment
8b2a9dd3  static-environment
9b34f55b  procedure-abs
c3dbec17  static-environment
eb3cfd03  procedure
```

Web failures:

```text
21f3228c  static-environment-abs
5387d23d  dynamic-environment
97e1d977  static-environment-abs
a2a71197  procedure-abs
```

These are observed benchmark failures, not proof that each failure is a
retrieval miss. Assembly, reader answer selection, and abstention behavior still
need layer-specific diagnosis before attributing cause.

## Runtime Fixes Required To Complete These Runs

Two real query-path bugs were found and fixed before the successful runs:

- Element hits were being read as parent evidence events, so an element hash was
  checked against the parent event hash. Element reads now call
  `read_evidence_element()` directly.
- A stale or mismatched evidence handle raised `RecordNotFound` out of the query
  loop. It is now returned to the model as a tool error so one stale handle does
  not abort all prompt construction.

The cache checkpoint path was also hardened:

- the workspace copy excludes live SQLite `-wal`, `-shm`, and journal files;
- the database is copied with SQLite's online backup API;
- the recovered enterprise cache passed `PRAGMA integrity_check`, contains 25
  completed Dreaming jobs, 3,573 semantic vectors, and 0 pending vectors.

The benchmark runner now also resolves the Gradus code root correctly for cache
fingerprints and accepts a legacy exact run directory as an explicit memory
cache source. The wrapper uses an offline conservative token counter for the
text-only slice; this removes the irrelevant Hugging Face Qwen processor
download while leaving DashScope semantic embeddings enabled.

The enterprise follow-up repair then fixed the remaining semantic path:

- source event hashes are no longer replaced by truncated embedding-text hashes;
- long events are represented as overlapping bounded windows whose parent event
  identity and exact character span remain available;
- `memory_read` and final rehydration read the selected window instead of
  starting from the event beginning;
- semantic document windows use a generic `12,000`-character budget;
- network embedding batches run concurrently while SQLite writes remain on one
  writer thread;
- provider requests are bounded by both item count and a `24,000`-character
  payload budget;
- the same enterprise 20-question slice improved from `8/20` to `11/20`, with
  semantic hash mismatch questions reduced from `5` to `0`.

The regenerated manifest scans 150 active Python sources across `gradus/`,
`mneme/`, and `bench/` (excluding tests, virtual environments, hidden files,
and prior run artifacts). Question-ID leakage violations: `0`.

## Current Decision

Phase M remains **in progress**. The repaired full-route result is enterprise
`11/20` and web `16/20` (`27/40` combined), but this is still a single run of
the repaired pipeline and not repeated generalization acceptance.

The next release gate is to repeat the same complete pipeline on the same two
slices and report the median, UNKNOWN count, token cost, latency, route
timeouts, and changed question outcomes without hard-coding question IDs,
answers, domains, or question types.

## Historical Lexical Scope

Phase M freezes the current lexical K/L/O/P retrieval pipeline. The A-F route
ladder is skipped by explicit user direction and is not a release gate.

Accepted runtime identity:

```text
model: deepseek-v4.1-flash
temperature: 0
top-p: 0.95
top-k: 20
reader thinking: enabled
max completion tokens: 8192
memory context max: 200000
memory config: bench/configs/lme_mneme_lexical.json
routes:
  memory_fts
  evidence_event_fts
  evidence_element_fts
embedding: disabled
fallback: lexical only
```

Semantic routes remain available for experiments but are not part of this release
candidate because their controlled effect has not cleared a repeated gate.

## Historical Lexical Slices

Frozen repeated slice:

- `gradus-text-heldout12-phaseh`
- 11 text questions: enterprise 5, web 6

Independent slice:

- `gradus-text-m-independent12-v1`
- 12 text questions: one per `(domain, question_type)` group
- Overlap with heldout12: `0`
- Both slices use the same 200-trajectory haystack SHA:
  `1c8dba73ab4f262dfb97553729027c0086c21308cd721c6391764b9f9e1f8a23`
- The independent run reuses the heldout12 memory state; no new Dreaming or
  benchmark answer information is introduced.

## Historical Lexical Results

Frozen heldout12:

| Run | Correct | Unknown |
|---|---:|---:|
| Immediate pre-L control | 5/11 | 3 |
| L1 treatment run 1 | 7/11 | 0 |
| L1 treatment run 2 | 7/11 | 0 |

Both treatment runs had:

```text
treatment-only: 2
control-only:   0
neither:        4
```

Repeated treatment median: `7/11`.

Independent12:

| Domain | Correct | Questions | Prompt tokens | Completion tokens | Query seconds |
|---|---:|---:|---:|---:|---:|
| enterprise | 3 | 6 | 15,538 | 2,771 | 618.40 |
| web | 4 | 6 | 16,677 | 4,937 | 433.85 |
| **total** | **7** | **12** | **32,215** | **7,708** | **1,052.25** |

Independent12 reads:

```text
correct: 7/12
unknown: 2
reader skips: 0
context truncations: 0
```

Independent context diagnostics:

```text
context blocks: 73
duplicate body blocks: 0
submitted results: 78
rendered results: 74
duplicate bodies removed at assembly: 4
incomplete materialization from budget/truncation: 20
mechanical assembly loss questions: 0
```

## Historical Lexical Generalization Gap

Frozen heldout12 rate: `7/11 = 63.6%`.

Independent12 rate: `7/12 = 58.3%`.

Observed gap: `-5.3 percentage points`.

This is a single independent run on only 12 questions. It is not enough to
declare a stable generalization gap, but it is also not strong enough to claim
Phase M complete. A second independent repeat is required before release
acceptance.

## Historical Lexical Failure Layers

The independent slice used the lexical diagnostic without a new manual oracle:

```text
enterprise: 3 correct, 3 ambiguous/unverifiable
web:        4 correct, 2 ambiguous/unverifiable
```

These labels are diagnostic heuristics, not new gold evidence. No independent
reader or retrieval failure was hidden by changing evaluator behavior.

## Historical Leakage And Reproducibility

The release manifest is:

```text
docs/research/2026-LME-V2-M-release-manifest.json
```

It records:

- config SHA-256 and route policy;
- slice manifest SHA-256 and trajectory SHA;
- runtime source hashes;
- run arguments and metrics;
- git commit/dirty state at manifest creation.

Question-ID leakage scan:

```text
runtime Python files scanned: 123
question-ID leakage violations: 0
```

No benchmark question ID, gold answer, domain branch, or hidden question-type
switch was found in active `gradus/` or `mneme/` Python sources by this scan.

## Historical Lexical Decision

Current status: **M in progress**.

Accepted mechanisms for the release candidate:

- lexical route contract and bounded retrieval budgets;
- exact source rehydration and evidence deduplication;
- default visibility and lifecycle governance;
- bounded scope consolidation and Bootstrap precedence.

Remaining release gates:

1. Repeat the independent12 slice at least once more with identical settings.
2. Report independent median, UNKNOWN, Rescue/Harm against the frozen control,
   tokens, latency, duplication, and source coverage.
3. Do not promote semantic routes into the accepted release without a separate
   controlled evaluation.
4. Freeze the final manifest only after the independent repeat.

# LongMemEval-V2 Unattended Run

Last updated: 2026-11-29 Asia/Shanghai

## Goal

Establish a reproducible 2026 LongMemEval-V2 baseline before changing Gradus
memory behavior. The run uses the official dataset, official memory interface,
official prompt, and official deterministic scoring. No benchmark-specific
answer rules are added to `mneme`.

## Slice

- Dataset: LongMemEval-V2, `lme_v2_small`
- Questions: 60 text-only questions
- Domains: enterprise 30, web 30
- Groups: 5 questions from each of the 12 text question types
- Images excluded because the wrapper currently substitutes the official
  multimodal processor with a text-only tokenizer
- Selection: SHA-256 rank within each `(domain, question_type)` group
- Seed: `gradus-lme-v2-2026-text-only-v1`
- Runtime data:
  `H:\bench\memory-bench\data\longmemeval-v2\slices\gradus-text-60-v1`
- Trajectory pruning: 200 referenced trajectories, 170,975,608 bytes
- Full trajectory SHA-256 before pruning:
  `1c8dba73ab4f262dfb97553729027c0086c21308cd721c6391764b9f9e1f8a23`

Pruning only removes trajectories that no selected question references. It does
not alter questions, haystack membership, prompt construction, memory code,
model parameters, or scoring.

## Runner

- Reader: `deepseek-v4.1-flash`
- Temperature: 0
- Top-p: 0.95
- Top-k: 20
- Reader thinking: enabled
- Max completion tokens: 8192
- Reader concurrency: 2 per domain process
- Prompt build workers: 4
- Bounded global concurrency: 2 to 4 independent processes
- Separate output directory for every job and retry
- No correctness-based retry

The runner records process state, free memory, free disk, return codes, command
lines, stdout, and stderr under `H:\bench\memory-bench\results`.

## Pilot Pair

The earlier 10-question enterprise pilot was re-analyzed with the official
fields `score_bool`, `response_parsed_boxed`, and `answer_gold`.

| Metric | no retrieval | Gradus raw |
|---|---:|---:|
| Correct | 0/10 | 1/10 |
| Unknown | 9 | 3 |
| Prompt tokens | 2,032 | 204,842 |
| Completion tokens | 3,132 | 20,467 |
| Memory context tokens | 0 | 218,731 |
| Memory queries | 0 | 23.45 s |
| Rendered state slices | 0 | 141 |
| Unique trajectories | 0 | 20 |

The only Gradus-only correct answer was procedure question `0b50ca0d`.

This pilot is not decision-grade because it covers one domain and only three
question types. It nevertheless exposed concrete context amplification: six
ranked state hits expanded to 11-17 rendered slices per question, with only
1-3 unique trajectories. Adjacent states of the same trajectory repeatedly
occupied the prompt.

## Environment Errors

| Run | Error | Resolution |
|---|---|---|
| `lme-v2-60-v1-baseline` | Official environment lacks `httpx` | Installed into its existing uv virtual environment; no model calls occurred |
| `lme-v2-60-v1-baseline-retry1` | Official environment lacks `jinja2` | Installed into its existing uv virtual environment; raw runs failed during prompt construction |
| `lme-v2-60-v1-baseline-retry1` | Two no-retrieval jobs returned an empty reader response near completion | Added wrapper-only empty-response retry with bounded 8192/16384/32768 completion budgets |
| `lme-v2-60-v1-raw-retry2` | Processes started before the empty-response wrapper patch | Preserved failed artifacts and reran under a new run ID |
| `lme-v2-60-v1-*-retry2/3` | Abstention scoring failed because evaluator settings were not passed | Added the official evaluator model, base URL, key environment, retry budget, and timeout |
| `lme-v2-60-v1-*-retry2/3` | Evaluator client lacked `x-opencode-session` | Patched both synchronous and asynchronous OpenAI clients in the wrapper |
| Completed generations were lost when scoring failed | Added prompt-hash-keyed `reader_cache.jsonl`; reruns reuse only successful reader responses |

These failures occurred before a complete result could be scored. They are not
counted as wrong answers. Correctly generated answers are never selectively
rerun based on correctness.

## Baseline Results

Completed run sources:

- no retrieval, enterprise:
  `H:\bench\memory-bench\results\lme-v2-60-v1-no-retrieval-retry3-no_retrieval-enterprise`
- no retrieval, web:
  `H:\bench\memory-bench\results\lme-v2-60-v1-no-retrieval-retry3-no_retrieval-web`
- Gradus raw, enterprise:
  `H:\bench\memory-bench\results\lme-v2-60-v1-raw-retry4-gradus_raw-enterprise`
- Gradus raw, web:
  `H:\bench\memory-bench\results\lme-v2-60-v1-raw-retry4-gradus_raw-web`

| Metric | no retrieval | Gradus raw |
|---|---:|---:|
| Correct | 3/60 (5.0%) | 18/60 (30.0%) |
| Unknown | 38 | 12 |
| Prompt tokens | 13,545 | 1,271,838 |
| Completion tokens | 93,712 | 169,220 |
| Total tokens | 107,257 | 1,441,058 |
| Memory context tokens | 0 | 1,383,276 |
| Memory query time | 0.0001 s | 203.24 s |
| Rendered state slices | 0 | 902 |
| Unique trajectories across questions | 0 | 182 |

Paired outcomes:

- both correct: 3
- Gradus raw only: 15
- no retrieval only: 0
- neither correct: 42

By question type:

| Type | no retrieval | Gradus raw |
|---|---:|---:|
| dynamic-environment | 2 | 4 |
| dynamic-environment-abs | 0 | 2 |
| procedure | 0 | 5 |
| procedure-abs | 0 | 1 |
| static-environment | 1 | 5 |
| static-environment-abs | 0 | 1 |

The gain is not caused by one domain: enterprise improved from 0/30 to
7/30, and web improved from 3/30 to 11/30.

## Failure Diagnostics

The offline evidence diagnostic uses exact normalized gold phrases only. It
therefore under-identifies derived and abstention answers; it is a diagnostic,
not a scorer.

| Class | Questions |
|---|---:|
| Correct | 18 |
| Gold phrase present in rendered context but answer wrong | 5 |
| Candidate gold trajectory retrieved, exact phrase not in rendered context | 5 |
| Candidate gold trajectory not retrieved | 5 |
| No exact lexical gold evidence found in the question haystack | 27 |

The failures are mixed. The immediate bottleneck is not only retrieval: at
least five wrong answers had exact gold text in the rendered context, and five
more had the containing candidate trajectory in context without the exact
phrase rendered.

Context amplification is confirmed across all 60 questions:

- 902 rendered state headers for 60 questions
- 182 unique retrieved trajectories across all questions
- average 15.0 rendered states per question
- average 3.0 unique trajectories per question
- average 23,054 prompt tokens per question

This does not prove that removing duplication will improve accuracy. It does
show that the raw baseline spends most of its context repeatedly rendering
adjacent states from a small number of trajectories.

## Change Policy

After the baseline is complete:

1. Separate retrieval misses from answer-selection errors.
2. Select one mechanism supported by official baseline evidence and observed
   Gradus behavior.
3. Implement it outside benchmark-specific logic.
4. Run the same 60 questions with the same model and scoring.
5. Keep it only if paired correctness improves, or if substantial cost falls
   without correctness loss.

The current leading hypothesis is redundant adjacent-state expansion. It is not
yet approved as a fix; the 60-question baseline must first show whether the
redundancy persists across domains and whether answer failures are retrieval
misses rather than reasoning errors.

## Improvement 1: Coverage-First State Windows

Status: retained after paired evaluation.

Observed baseline behavior:

- `top_k=6` state hits produced about 15 rendered state slices per question.
- The six hits produced only about three unique trajectories per question.
- Candidate trajectories were often missing even when lower-ranked states from
  a different trajectory could have fit the same six-hit budget.

Change:

1. Keep the same BM25 scores and the same six-slot budget.
2. Fill the six slots with the highest-ranked state from distinct trajectories
   first.
3. If fewer than six trajectories have positive scores, fill remaining slots
   with the best same-trajectory windows that do not overlap an already selected
   window.
4. If the haystack is still too small, fill any remaining slots in rank order.
5. Expand each selected center with the existing radius-one window.

This is one cohesive selection mechanism, not extra retrieval. It preserves
the original query, corpus, ranker, `top_k`, neighboring-state radius, renderer,
and model.

Official design reference:

- LongMemEval-V2 `AgentRunbook-R` merges candidate blocks, removes duplicate
  entry IDs, applies a bounded merge budget, and returns selected trajectory
  spans rather than repeatedly rendering every adjacent state from one raw
  top-k list.

Acceptance rule:

- Keep only if paired accuracy improves, or if context/token cost falls
  materially with no correctness loss.
- Revert on a net correctness regression.

## Coverage Evaluation

Run sources:

- enterprise:
  `H:\bench\memory-bench\results\lme-v2-60-v1-raw-coverage1-gradus_raw-enterprise`
- web:
  `H:\bench\memory-bench\results\lme-v2-60-v1-raw-coverage1-gradus_raw-web`

| Metric | raw baseline | coverage-first |
|---|---:|---:|
| Correct | 18/60 (30.0%) | 22/60 (36.7%) |
| Unknown | 12 | 8 |
| Prompt tokens | 1,271,838 | 1,408,922 |
| Completion tokens | 169,220 | 208,169 |
| Total tokens | 1,441,058 | 1,617,091 |
| Memory context tokens | 1,383,276 | 1,533,544 |
| Memory query time | 203.24 s | 197.60 s |
| Rendered state slices | 902 | 1,023 |
| Unique trajectories across questions | 182 | 360 |

Paired outcomes:

- both correct: 16
- coverage-first only: 6
- raw baseline only: 2
- neither correct: 36

Net change: +4 correct questions, or +6.7 percentage points.

The six gains were `1cf04706`, `6f9cb5fc`, `767e4106`, `984022b1`,
`b05cf470`, and `ee5252a3`. The two regressions were `23aecb38` and
`eff00409`.

The improvement increased token cost. It is retained because the acceptance
rule prioritizes correctness and the paired result has a positive net gain with
no whole-domain regression. The result is not a claim that the mechanism
reduces context cost.

The exact-phrase diagnostic changed as follows:

- candidate trajectory retrieved but phrase not rendered: 5 to 3
- candidate trajectory not retrieved: 5 to 3
- phrase present in context but answer wrong: 5 to 6
- no exact lexical gold evidence: 27 to 26

This is consistent with broader trajectory coverage improving retrieval, while
conflict selection and answer synthesis remain major sources of error.

## Verification

- Full offline suite with inherited `GIT_CONFIG_*` variables present:
  `1165 passed, 16 failed, 28 skipped, 96 subtests passed`.
- The 16 failures were all `git init` failures caused by incomplete inherited
  Git command-line config, matching the previously documented environment trap.
- Full offline suite after clearing the inherited variables:
  `1181 passed, 28 skipped, 96 subtests passed`.
- Synthetic coverage check confirms two competing trajectories both receive a
  slot when `top_k=2`.

## Decision

Keep the coverage-first state-window selection as the first validated 2026
LongMemEval-V2 improvement.

Do not tune further on this 60-question slice. Additional changes should be
evaluated on fresh held-out text questions or another 2026 benchmark so that
the two observed regressions do not become overfitting targets.

## Later Experience-Projection Evaluation

A separate 2026 experience pipeline was evaluated after the coverage result:

- raw trajectories and a rebuildable compact index were added to memory core;
- hierarchical trajectory-to-span retrieval was tested against coverage-first.

Development 48-question result:

- coverage-first: 15/48
- hierarchical v1: 14/48

Fresh validation results:

- 36 questions: coverage-first 14/36, hierarchical 8/36
- 44 fresh questions, soft projection fusion plus adjacent spans:
  coverage-first 18/44, projection fusion 12/44

The projection-fusion variant also increased query latency. It is rejected as
an automatic prompt signal and as a replacement for coverage-first benchmark
rankings. Raw evidence capture, index rebuildability, exact evidence lookup, and
combined fact/experience `memory.search` are retained.

The rejected projection-fusion path remains historical context only; it is not
part of the active pipeline or a selectable mode.

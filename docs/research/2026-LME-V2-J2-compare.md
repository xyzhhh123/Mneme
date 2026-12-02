# LongMemEval-V2 Phase J2 State-Comparison Ablation

Date: 2026-11-30 Asia/Shanghai

## Scope

- Slice: `gradus-text-heldout12-phaseh`
- Questions: 11 text-only questions
- Domains: enterprise 5, web 6
- Treatment runs:
  - `lme-heldout12-phasej-j2-compare-r2`
  - `lme-heldout12-phasej-j2-compare-r3`
  - `lme-heldout12-phasej-j2-compare-r4`
- Treatment config: `bench/configs/lme_mneme.json`
- Reader/query model: `deepseek-v4.1-flash`
- Temperature: 0
- Reader thinking: enabled
- Correctness-based reruns: none

The treatment added one generic query-agent tool:

```text
memory_compare_states(result_a, result_b)
```

The tool compares the atomic elements of two evidence states already returned
by `memory_search`. The diff is navigation only; final context is still
rehydrated from exact `memory_read` sources.

## Result

J0 repeated baseline on the same slice:

```text
7/11, 6/11, 5/11
median: 6/11
```

J2 treatment runs:

```text
r2: enterprise 2/5, web 4/6, combined 6/11
r3: enterprise 3/5, web 4/6, combined 7/11
r4: enterprise 2/5, web 3/6, combined 5/11
median: 6/11
```

Against the immediately preceding `phasej-r1-eventstate` run:

```text
baseline: 2/5 + 3/6 = 5/11
r2 treatment: 2/5 + 4/6 = 6/11
r3 treatment: 3/5 + 4/6 = 7/11
r4 treatment: 2/5 + 3/6 = 5/11
median treatment: 6/11
```

Pairing by domain:

```text
enterprise: both correct 2, neither correct 3
web:        both correct 3, treatment-only 1, neither correct 2
```

The one-question web gain is not enough to establish a stable improvement
because the J0 baseline median is already `6/11`.

## Did The Tool Actually Run?

The treatment trace contains `memory_compare_states` on only one question:

```text
c4c0e117  (enterprise)
```

The tool was not invoked in the web domain.

The target question `c4c0e117` still ended with `UNKNOWN`; adding the diff did
not fix that case in this run. The state-comparison tool therefore did not
demonstrate a retrieval or answer improvement.

## Cost And Context

| Metric | Baseline enterprise | J2 enterprise | Baseline web | J2 web |
|---|---:|---:|---:|---:|
| Correct | 2/5 | 2/5 | 3/6 | 4/6 |
| Reader prompt tokens | 11,938 | 15,188 | 22,932 | 13,728 |
| Reader completion tokens | 11,999 | 15,022 | 10,485 | 10,659 |
| Reader total tokens | 23,937 | 30,210 | 33,417 | 24,387 |
| Memory context tokens | 15,794 | 15,550 | 24,033 | 13,796 |
| Memory query seconds | 288.50 | 993.59 | 509.14 | 787.28 |
| Rendered context slices | 6 | 7 | 14 | 9 |

The J2 run was much more expensive on the query side in both domains. The
single-run score is therefore not sufficient evidence to retain the mechanism.

## Decision

J2 is rejected.

Reasons:

1. treatment equals the J0 median `6/11`;
2. the tool was used on only one of eleven questions;
3. the target dynamic-transition question still failed;
4. query cost increased substantially;
5. three repeats tie the baseline median at `6/11`.

The active query-agent and retrieval changes from J2 have been removed. Keep
this record as a negative result; do not reintroduce the tool without a new
mechanism and a new predeclared gate.

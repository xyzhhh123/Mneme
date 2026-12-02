# pre-L control vs L1 exact element

Generated: `2026-12-01T02:05:12.755053+00:00`

## Summary

| Metric | pre-L control | L1 exact element |
|---|---:|---:|
| question_count | 5 | 5 |
| correct | 2 | 3 |
| accuracy | 0.4 | 0.6 |
| unknown | 3 | 0 |
| prompt_tokens | 11904 | 15672 |
| completion_tokens | 30025 | 26057 |
| total_tokens | 41929 | 41729 |
| memory_context_tokens | 11938 | 15839 |
| memory_query_seconds | 352.2932 | 323.9009 |
| context_slices | 7 | 5 |
| context_unique_trajectories | 4 | 5 |
| context_blocks | 18 | 20 |
| context_unique_sources | 18 | 20 |
| context_unique_bodies | 18 | 20 |
| context_duplicate_sources | 0 | 0 |
| context_duplicate_bodies | 0 | 0 |
| assembly_event_count | 0 | 0 |
| assembly_submitted_results | 0 | 0 |
| assembly_rendered_results | 0 | 0 |
| assembly_duplicate_body_results | 0 | 0 |
| assembly_incomplete_results | 0 | 0 |
| assembly_loss_questions | 0 | 0 |

## Paired Outcomes

- both correct: 2
- L1 exact element only: 1
- pre-L control only: 0
- neither correct: 2

## By Question Type

| Type | pre-L control correct | L1 exact element correct |
|---|---:|---:|
| dynamic-environment | 0 | 0 |
| dynamic-environment-abs | 0 | 0 |
| procedure | 1 | 1 |
| static-environment | 0 | 1 |
| static-environment-abs | 1 | 1 |

## Question Outcomes

| Question | Type | Outcome | Gold | pre-L control answer | L1 exact element answer |
|---|---|---|---|---|---|
| 233f9f09 | dynamic-environment | neither_correct | C | UNKNOWN | F |
| 2e90de97 | static-environment | treatment_only | Number, State | UNKNOWN | Number, State |
| 5849c18b | static-environment-abs | both_correct | None of those five forms shows a read-only case number with the prefix TASK. | None of the five forms; no listed form shows a TASK-prefixed read-only number. TASK is the generic Task-table prefix, while the observed forms use prefixes such as PRB, PAM/INC, PTSK, RITM, or no case number. | None of the listed forms displays a TASK-prefixed case number. Change Request, Problem, and Incident use CHG, PRB, and INC prefixes respectively; Hardware and User do not display a TASK-prefixed number. |
| c4c0e117 | dynamic-environment-abs | neither_correct | nothing disappears | UNKNOWN | Assigned to |
| e334d5c6 | procedure | both_correct | E | E | E |

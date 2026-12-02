# independent web vs independent web

Generated: `2026-12-01T06:23:16.769240+00:00`

## Summary

| Metric | independent web | independent web |
|---|---:|---:|
| question_count | 6 | 6 |
| correct | 4 | 4 |
| accuracy | 0.6667 | 0.6667 |
| unknown | 1 | 1 |
| prompt_tokens | 16677 | 16677 |
| completion_tokens | 4937 | 4937 |
| total_tokens | 21614 | 21614 |
| memory_context_tokens | 17078 | 17078 |
| memory_query_seconds | 433.8532 | 433.8532 |
| context_slices | 9 | 9 |
| context_unique_trajectories | 6 | 6 |
| context_blocks | 38 | 38 |
| context_unique_sources | 27 | 27 |
| context_unique_bodies | 38 | 38 |
| context_duplicate_sources | 11 | 11 |
| context_duplicate_bodies | 0 | 0 |
| assembly_event_count | 6 | 6 |
| assembly_submitted_results | 39 | 39 |
| assembly_rendered_results | 38 | 38 |
| assembly_duplicate_body_results | 1 | 1 |
| assembly_incomplete_results | 9 | 9 |
| assembly_loss_questions | 0 | 0 |

## Paired Outcomes

- both correct: 4
- independent web only: 0
- independent web only: 0
- neither correct: 2

## By Question Type

| Type | independent web correct | independent web correct |
|---|---:|---:|
| dynamic-environment | 1 | 1 |
| dynamic-environment-abs | 0 | 0 |
| procedure | 1 | 1 |
| procedure-abs | 1 | 1 |
| static-environment | 1 | 1 |
| static-environment-abs | 0 | 0 |

## Question Outcomes

| Question | Type | Outcome | Gold | independent web answer | independent web answer |
|---|---|---|---|---|---|
| 0c6b0c60 | static-environment | both_correct | Past 24 hours, Past week, Past month, Past year, All time | Past 24 hours, Past week, Past month, Past year, All time | Past 24 hours, Past week, Past month, Past year, All time |
| 2ee130d2 | dynamic-environment | both_correct | false | False | False |
| 86f00073 | static-environment-abs | neither_correct | there is no such number | UNKNOWN | UNKNOWN |
| 8a8f6aac | dynamic-environment-abs | neither_correct | There is no button between "Edit" and "Remove item" there. | Edit | Edit |
| a363341d | procedure-abs | both_correct | This is not achievable because our forum does not offer a Top time range of past 12 hours. | The premise is flawed: the forum’s time filter offers Past 24 hours, Past week, Past month, Past year, and All time, but no Past 12 hours option. Therefore the requested top three posts from the past 12 hours cannot be selected as stated, so the number of clicks cannot be determined. | The premise is flawed: the forum’s time filter offers Past 24 hours, Past week, Past month, Past year, and All time, but no Past 12 hours option. Therefore the requested top three posts from the past 12 hours cannot be selected as stated, so the number of clicks cannot be determined. |
| b4dcf650 | procedure | both_correct | sale, change, save | Change, [global] Sale Change, Save | Change, [global] Sale Change, Save |

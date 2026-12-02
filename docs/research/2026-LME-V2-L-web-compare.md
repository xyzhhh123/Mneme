# pre-L control vs L1 exact element

Generated: `2026-12-01T02:05:13.362635+00:00`

## Summary

| Metric | pre-L control | L1 exact element |
|---|---:|---:|
| question_count | 6 | 6 |
| correct | 3 | 4 |
| accuracy | 0.5 | 0.6667 |
| unknown | 0 | 0 |
| prompt_tokens | 15665 | 15722 |
| completion_tokens | 8464 | 7185 |
| total_tokens | 24129 | 22907 |
| memory_context_tokens | 15953 | 15904 |
| memory_query_seconds | 443.931 | 354.5276 |
| context_slices | 10 | 15 |
| context_unique_trajectories | 7 | 8 |
| context_blocks | 38 | 33 |
| context_unique_sources | 33 | 25 |
| context_unique_bodies | 29 | 29 |
| context_duplicate_sources | 5 | 8 |
| context_duplicate_bodies | 9 | 4 |
| assembly_event_count | 0 | 0 |
| assembly_submitted_results | 0 | 0 |
| assembly_rendered_results | 0 | 0 |
| assembly_duplicate_body_results | 0 | 0 |
| assembly_incomplete_results | 0 | 0 |
| assembly_loss_questions | 0 | 0 |

## Paired Outcomes

- both correct: 3
- L1 exact element only: 1
- pre-L control only: 0
- neither correct: 2

## By Question Type

| Type | pre-L control correct | L1 exact element correct |
|---|---:|---:|
| dynamic-environment | 1 | 1 |
| dynamic-environment-abs | 0 | 1 |
| procedure | 1 | 1 |
| procedure-abs | 0 | 0 |
| static-environment | 1 | 1 |
| static-environment-abs | 0 | 0 |

## Question Outcomes

| Question | Type | Outcome | Gold | pre-L control answer | L1 exact element answer |
|---|---|---|---|---|---|
| 60f2b293 | static-environment | both_correct | three | three | three |
| d47ca5c8 | dynamic-environment-abs | treatment_only | No quantity-added text is shown in that notification. | You added Hiquphon Tweeters - Matched Pair (OW1-92mm Linn) to your shopping cart. | \text{“You added <product name> to your shopping cart.” It does not include a numeric quantity.} |
| e532c01e | static-environment-abs | neither_correct | You cannot. | Click the \text{“Hide”} / \text{“Hide −”} checkbox or button associated with the submission or comment you want to hide. For comments, this appears as the \text{“Hide −”} checkbox next to the comment heading; for submissions, use the corresponding \text{“Hide”} control on the submission. | \text{Use the “Hide −” checkbox next to the submission or comment; check it to hide that item.} |
| edc22f24 | procedure-abs | neither_correct | The premise is false. That bulk-update workflow does not expose a separate `Pricing` tab with an `On Sale` toggle. | Pricing tab, On Sale toggle, Change checkbox, Save button | Pricing, Change, On Sale, Save |
| fec652a9 | procedure | both_correct | forums, create forum | Forums, Create forum | Forums, Create forum |
| ffa4e57e | dynamic-environment | both_correct | Attributes, Advanced Inventory, Websites | Attributes, Advanced Inventory, Websites | Attributes, Advanced Inventory, Websites |

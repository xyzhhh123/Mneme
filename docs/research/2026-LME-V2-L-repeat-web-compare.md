# pre-L control vs L1 repeat

Generated: `2026-12-01T02:30:43.071922+00:00`

## Summary

| Metric | pre-L control | L1 repeat |
|---|---:|---:|
| question_count | 6 | 6 |
| correct | 3 | 4 |
| accuracy | 0.5 | 0.6667 |
| unknown | 0 | 0 |
| prompt_tokens | 15665 | 17795 |
| completion_tokens | 8464 | 11564 |
| total_tokens | 24129 | 29359 |
| memory_context_tokens | 15953 | 18322 |
| memory_query_seconds | 443.931 | 629.3456 |
| context_slices | 10 | 12 |
| context_unique_trajectories | 7 | 8 |
| context_blocks | 38 | 27 |
| context_unique_sources | 33 | 22 |
| context_unique_bodies | 29 | 27 |
| context_duplicate_sources | 5 | 5 |
| context_duplicate_bodies | 9 | 0 |
| assembly_event_count | 0 | 6 |
| assembly_submitted_results | 0 | 42 |
| assembly_rendered_results | 0 | 27 |
| assembly_duplicate_body_results | 0 | 0 |
| assembly_incomplete_results | 0 | 25 |
| assembly_loss_questions | 0 | 0 |

## Paired Outcomes

- both correct: 3
- L1 repeat only: 1
- pre-L control only: 0
- neither correct: 2

## By Question Type

| Type | pre-L control correct | L1 repeat correct |
|---|---:|---:|
| dynamic-environment | 1 | 1 |
| dynamic-environment-abs | 0 | 0 |
| procedure | 1 | 1 |
| procedure-abs | 0 | 1 |
| static-environment | 1 | 1 |
| static-environment-abs | 0 | 0 |

## Question Outcomes

| Question | Type | Outcome | Gold | pre-L control answer | L1 repeat answer |
|---|---|---|---|---|---|
| 60f2b293 | static-environment | both_correct | three | three | three |
| d47ca5c8 | dynamic-environment-abs | neither_correct | No quantity-added text is shown in that notification. | You added Hiquphon Tweeters - Matched Pair (OW1-92mm Linn) to your shopping cart. | The pop-up confirmation says: “You added <product> to your shopping cart.” |
| e532c01e | static-environment-abs | neither_correct | You cannot. | Click the \text{“Hide”} / \text{“Hide −”} checkbox or button associated with the submission or comment you want to hide. For comments, this appears as the \text{“Hide −”} checkbox next to the comment heading; for submissions, use the corresponding \text{“Hide”} control on the submission. | On a subreddit listing, use the “Hide” link in each submission’s action row to hide that post from your view (click again/“Unhide” to restore it). For comments, open the submission and click the “Hide −” checkbox/toggle next to a comment to collapse/hide that comment thread; click it again to show it. These are per-user toggles, not moderator removals. |
| edc22f24 | procedure-abs | treatment_only | The premise is false. That bulk-update workflow does not expose a separate `Pricing` tab with an `On Sale` toggle. | Pricing tab, On Sale toggle, Change checkbox, Save button | The premise is flawed: the Update Attributes page in this Magento admin has no Pricing tab or On Sale toggle. The actual controls to use are Attributes (tab), Change (checkbox for Sale), [global] Sale Change (drop-down set to Yes), and Save (button). |
| fec652a9 | procedure | both_correct | forums, create forum | Forums, Create forum | Forums, Create forum |
| ffa4e57e | dynamic-environment | both_correct | Attributes, Advanced Inventory, Websites | Attributes, Advanced Inventory, Websites | Attributes, Advanced Inventory, Websites |

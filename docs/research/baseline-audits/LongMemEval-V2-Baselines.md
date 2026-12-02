# LongMemEval-V2 Baseline Source Audit

## Scope and Evidence Rules

Audited repository: `H:\bench\memory-bench\sources\LongMemEval-V2`

- Revision: `2cc8c540bdb87fe6761629b585e727e1c4704520` (`2026-08-09`).
- Audit date: `2026-11-29`.
- The audit was read-only. No paid model calls, benchmark runs, or product-code changes were made.
- The repository has no checked-in `aggregated_metrics.json`, `per_question.jsonl`, or submission result package. Its only measured baseline numbers are hard-coded values described as copied from the paper's main results table at `leaderboard/compute_lafs.py:24-47`.

Evidence labels used below:

- **SOURCE**: directly visible in checked-in code or assets.
- **PAPER-COPIED**: a number is present in the repository, but only as a hard-coded transcription of paper results, without raw run logs.
- **README-ONLY**: described in documentation but not verified by a run artifact or enough implementation detail.
- **BLACK-BOX**: behavior delegated to an external binary, model, SDK, or API whose internals are not in this repository.

## Public Surface

The README names six public implementations at `README.md:70-78`, while `run_eval.py` exposes seven methods at `evaluation/run_eval.py:21-29`. The additional public method is `agentrunbook_c_v2`; it has a launch script at `evaluation/scripts/run_agentrunbook_c_v2.sh:1-33`, but it is not added to the README baseline list or reproduction command list at `README.md:161-176`.

`agentrunbook_online_learning` is not a separate `memory_type` or CLI method. It is an optional mode inside `agentrunbook_c_v2`, enabled by `--enable-online-learning`; see `evaluation/run_eval.py:112-124`, `evaluation/run_eval.py:246-262`, and `evaluation/run_eval.py:273-278`. The online-learning assets and lifecycle are implemented in `memory_modules/agentrunbook_online_learning.py`.

## Official Measured Evidence

The leaderboard definition uses `overall_full_set * 100` for accuracy and `memory_query_avg_seconds` for latency; see `leaderboard/README.md:12-33`. The released reference frontier is the following **PAPER-COPIED** table from `leaderboard/compute_lafs.py:27-46`:

| Baseline | Small accuracy | Small query latency | Medium accuracy | Medium query latency |
|---|---:|---:|---:|---:|
| RAG: query -> slice + notes | 51.0 | 0.2 s | 45.9 | 0.3 s |
| Codex | 69.9 | 177.2 s | 68.7 | 185.8 s |
| AgentRunbook-R | 58.6 | 26.9 s | 57.0 | 25.8 s |
| AgentRunbook-C | 74.9 | 108.3 s | 70.1 | 139.9 s |

Important evidence limits:

- There is no official point for `no_retrieval`, RAG-without-notes, `agentrunbook_c_v2`, or online learning in the fixed frontier at `leaderboard/compute_lafs.py:35-47`.
- The repository does not contain the underlying per-question outputs or aggregated metrics for any row. These are paper transcriptions, not re-runnable evidence checked into this repository.
- Query latency excludes indexing, because the leaderboard consumes only `memory_query_avg_seconds` at `leaderboard/README.md:29-33`. The harness records query time separately from prompt-building/indexing at `evaluation/harness.py:565-573`; the final aggregate includes query and post-query timing but no insertion-time aggregate at `evaluation/harness.py:1447-1526`.

## Shared Harness Contract

Every baseline implements two operations: `insert(trajectory)` and `query(question, query_image)`; see the abstract interface at `memory_modules/memory.py:25-68`.

- **Question privacy is enforced.** A backend receives only question text, an optional image path, and an opaque run-local invocation ID. Dataset ID, type, gold answer, evaluator, and raw record stay in the harness. See `evaluation/harness.py:552-607`, `memory_modules/memory.py:102-122`, and the tests at `tests/test_query_privacy.py:50-82`.
- **Memory is built per haystack.** If all selected questions share one ordered haystack, the harness builds memory once and reuses it at `evaluation/harness.py:1169-1218`. Otherwise it constructs a separate memory instance and inserts that question's haystack at `evaluation/harness.py:1219-1233` and `evaluation/harness.py:749-824`.
- **Context is a flat list of text/image items.** Validation requires each item to be `{"type": "text"|"image", "value": non-empty-string}` and image paths must exist; see `evaluation/harness.py:305-330` and `memory_modules/memory.py:14-16`.
- **Reader prompt assembly is fixed.** The harness prepends `### Memory context:`, concatenates returned items, then appends the question and optional question image; see `evaluation/harness.py:517-549`.
- **Oversize context is truncated by item prefix.** The harness binary-searches the largest prefix under `--memory-context-max-tokens`, so late-ordered evidence can be dropped wholesale; see `evaluation/harness.py:408-452`. This makes each backend's context ordering part of its behavior.
- **Per-question workspaces may be compacted.** After a successful query with a non-shared workspace, the harness can delete unselected trajectory directories based on the backend's valid `trajectory_spans`; see `evaluation/harness.py:629-746` and `evaluation/harness.py:812-817`. This affects Codex, AgentRunbook-C, and AgentRunbook-C V2. RAG and AgentRunbook-R do not emit that attempt summary, so their workspaces are not compacted by this path.

## Shared Storage and Prompt Utilities

### `trajectory_store.py`

**SOURCE:** This module is the common file-backed evidence layer, not a semantic memory index.

- `prepare_trajectory_insert` accepts either public flat `states` or V3-style `content` plus `observation`, validates both forms, resolves screenshots, and normalizes them to `trajectory.json` plus a `screenshots/` tree; see `memory_modules/trajectory_store.py:180-373`.
- The logical fingerprint covers ID, goal, outcome, start URL, actions, and state URL/action/thought/text. It intentionally excludes screenshot paths, and is used to detect pooled-artifact drift; see `memory_modules/trajectory_store.py:83-177`.
- Materialization creates relative screenshot symlinks or copies when symlinks fail, then writes `trajectory.json`; see `memory_modules/trajectory_store.py:376-394`.
- Pool validation checks the fingerprint, referenced screenshots, screenshot count, and directory shape at `memory_modules/trajectory_store.py:397-467`.

Consequences:

- Screenshots remain external evidence and can be reopened by pointer.
- Renaming or moving screenshots does not change the logical trajectory fingerprint.
- It deduplicates neither alternate IDs with the same logical content nor conflicting semantic claims.

### `support.py`

**SOURCE:** This module supplies the shared procedure/hint-note prompt, screenshot encoding, simple AXTree lookup, action annotation, response extraction, and generated-note JSON parsing.

- The note prompt version is `qwen_v6_retrieval_safe`; see `memory_modules/support.py:15-16`.
- The note-generation contract asks for one procedure note and one hint note, grounded in goal, outcome, thoughts, actions, and screenshots, with exact UI labels and explicit failed-run handling; see `memory_modules/support.py:16-50`.
- Repair and normalization only accept the required title, description, and bullet-content shape; see `memory_modules/support.py:51-60` and `memory_modules/support.py:170-231`.
- Action annotation uses Python AST parsing of simple call expressions and only recognizes literal object IDs in the first argument, or first two for drag-and-drop; see `memory_modules/support.py:83-138`.

The AST annotation is useful but narrow. A new action encoding can silently lose UI-label context rather than fail loudly.

## Baseline at a Glance

| Baseline | Durable representation | Query-time retrieval | Agentic work | Official point |
|---|---|---|---|---|
| `no_retrieval` | None | None | None | None |
| `rag_query_to_slice` | Raw AXTree state slices plus embeddings and screenshot-backed trajectory files | Embed raw question, top-6 raw slices | None at query time | None |
| `rag_query_to_slice_notes` | Raw slices, procedure/hint notes, all embeddings, screenshots | Embed raw question across notes and raw slices | Note generation during indexing only | Yes, 51.0/45.9 |
| `agentrunbook_r` | Raw slices, transition events, procedure/hint notes, embeddings, screenshots | LLM query planner, multi-pool semantic search, optional LLM rerank | Planner and optional reranker | Yes, 58.6/57.0 |
| `codex` | Materialized trajectory files and screenshots | External Codex agent explores files and selects spans | Full Codex subprocess | Yes, 69.9/68.7 |
| `agentrunbook_c` | Same files, plus deterministic trajectory summaries | Codex uses summaries and focused helper, then selects spans | Summary stage plus Codex | Yes, 74.9/70.1 |
| `agentrunbook_c_v2` | Same as C, with optional learned strategy file | OpenAI Agents SDK file-system agent | SDK agent; optional consolidation agent | None |
| C V2 + online learning | C V2 plus mutable run-level strategy Markdown | Agent consults strategy before current evidence verification | SDK agent plus second Codex consolidation agent | None |

## `no_retrieval`

### Actual write path

**SOURCE:** `insert` is a no-op at `memory_modules/no_retrieval.py:10-11`. The harness still iterates the haystack and calls it at `evaluation/harness.py:790-792`, but nothing is copied, indexed, or persisted.

### Retrieval/read path

**SOURCE:** `query` ignores both question text and image and returns an empty list at `memory_modules/no_retrieval.py:13-18`.

### Context construction

**SOURCE:** The harness renders `### Memory context:\n(empty)` and then appends the question and optional image at `evaluation/harness.py:523-540`. The only environment knowledge available to the reader is its system prompt and any visual inference from the question image.

### Lifecycle/conflict handling

**SOURCE:** There is no state, persistence, deduplication, revision, or conflict lifecycle. All lifecycle hooks fall back to the no-op defaults in `memory_modules/memory.py:56-68` and `memory_modules/memory.py:124-140`.

### Agentic steps

None.

### Prompt dependencies

Only the harness-owned domain system prompt and question wrapper matter; see `evaluation/harness.py:71-90` and `evaluation/harness.py:517-549`.

### Official measured evidence

No point exists in the released frontier at `leaderboard/compute_lafs.py:35-47`. The README describes the method at `README.md:72` but gives no measured value.

### Clear strengths

- Cleanest possible memory-off control.
- Deterministic, zero indexing cost, and negligible memory-query latency.
- Useful for separating gains from the reader model's prior knowledge and question-image understanding.

### Costs/failure modes

- Almost all environment-specific non-abstention questions must fail unless the reader guesses or can answer from the image alone.
- It is not an abstention policy by itself: the system prompt asks for `UNKNOWN`, but the backend supplies no evidence and no evidence gate.
- It cannot demonstrate transfer, conflict handling, progressive disclosure, or provenance.

### Transferable to Gradus

Transfer only the experimental control: a fixed `memory off` operating point. It needs no Mneme core work.

### Benchmark-only

The implementation's only behavior is to participate in this harness. Nothing in the backend itself is reusable.

## `rag_query_to_slice`

### Actual write path

**SOURCE:** The shared RAG implementation is selected with `enable_notes=false` at `evaluation/run_eval.py:190-204` and `evaluation/memory_configs/rag_query_to_slice.json:1-35`.

- `insert` canonicalizes the trajectory and materializes screenshots at `memory_modules/rag.py:590-631`.
- It builds one raw-state entry per state. With radius 1, each entry contains the previous/current/next state AXTree, full action sequence, and local action sequence; see `memory_modules/rag.py:668-700` and `memory_modules/agentrunbook_r.py:2519-2540`.
- Raw State AXTree text is embedded with the configured embedding endpoint at `memory_modules/rag.py:683-688` and `memory_modules/agentrunbook_r.py:2503-2517`.
- The append-only representation is persisted as JSONL pools, NumPy embedding matrices, index metadata, and copied/symlinked trajectory evidence at `memory_modules/rag.py:958-977`.

### Retrieval/read path

**SOURCE:** Query does not inspect the question image (`_ = query_image`) at `memory_modules/rag.py:544-549`. It embeds the original question once and takes top-6 raw slices at `memory_modules/rag.py:555-560` and `memory_modules/agentrunbook_r.py:1399-1425`. There is no query rewriting, reranking, iterative search, or tool call.

### Context construction

**SOURCE:** Raw results become text blocks containing source query, rank, score, trajectory ID, goal, full action sequence, local slice actions, URLs, and AXTree text, plus one center-state screenshot per result; see `memory_modules/agentrunbook_r.py:1830-1896`. Raw results are the only memory items in this variant.

### Lifecycle/conflict handling

**SOURCE:** A duplicate trajectory ID raises, and an existing trajectory directory is never overwritten; see `memory_modules/rag.py:603-611`. There is no update, delete, semantic reconciliation, or note supersession. Reload changes are restricted to controller/retrieval fields while embedding/index/note mode must match; see `memory_modules/rag.py:305-355`.

### Agentic steps

No query-time agent. Embedding API calls happen during indexing and one query embedding call happens at read time.

### Prompt dependencies

The only prompt-like dependency is the embedding query instruction, defined at `memory_modules/agentrunbook_r.py:52-58` and normalized from config at `memory_modules/rag.py:286-291`. No LLM query planner is used.

### Official measured evidence

No standalone point in `leaderboard/compute_lafs.py:35-47`. Only the notes-enabled variant is represented.

### Clear strengths

- Excellent latency profile after indexing.
- High-fidelity raw AXTree evidence with screenshots and action context.
- Simple failure model and easy to reproduce relative to agentic baselines.
- No benchmark metadata leaks into retrieval.

### Costs/failure modes

- One embedding entry per state causes large raw pools and storage growth.
- Does not use the question image even when screenshot alignment is essential.
- No query expansion means one poor lexical/semantic formulation controls the entire retrieval result.
- Context ordering is deterministic but the harness can truncate late raw items; see `evaluation/harness.py:408-452`.
- Indexing cost is invisible to the leaderboard's query-latency metric.

### Transferable to Gradus

The transferable pattern is an evidence-first progressive disclosure layer: store raw observations with stable trajectory/state pointers, retrieve a compact set, and expand only selected spans. Mneme already has append-only evidence and exact anchors. A compact trajectory/history navigation layer is still a Phase K/L candidate, not an implemented feature. Benchmark-specific screenshot/state semantics remain an adapter concern.

Do not copy the per-state vector fan-out blindly. For Mneme, raw evidence should be linked to a compact session/action projection first, then embedded or BM25-ranked only where that layer is available.

### Benchmark-only

- Fixed radius-1 state slices.
- One raw index entry per benchmark state.
- Qwen embedding instruction tuned for this benchmark.
- Haystack-local rebuild and LAFS query timing.

## `rag_query_to_slice_notes`

### Actual write path

**SOURCE:** This variant enables notes at `evaluation/run_eval.py:199` and `evaluation/memory_configs/rag_query_to_slice_notes.json:29-33`. It uses the same raw-slice write path, then calls `_build_note_entries` for every trajectory at `memory_modules/rag.py:640-656` and `memory_modules/rag.py:677-700`.

Each note-generation request sends the goal, outcome, annotated action trace, every state thought, and every state screenshot to the Qwen controller at `memory_modules/agentrunbook_r.py:2542-2589`. It asks for a procedure note and a hint note under the shared prompt at `memory_modules/support.py:16-60`. Parse failure triggers a repair call, then a deterministic fallback note at `memory_modules/agentrunbook_r.py:2635-2694`.

### Retrieval/read path

**SOURCE:** Query embeds the original question for raw slices, then separately embeds it for procedure notes and again for hint notes; see `memory_modules/rag.py:555-588`. It takes raw top-6 and top-3 per note type. There is no planner or reranker.

### Context construction

**SOURCE:** Notes are placed before raw evidence at `memory_modules/rag.py:566-570`. Note context includes title, description, content, rank, score, and trajectory ID at `memory_modules/agentrunbook_r.py:1746-1781`; raw evidence follows the same construction as slice-only.

This order matters because the harness truncates by prefix. With oversize context, raw evidence is more likely to be dropped than notes.

### Lifecycle/conflict handling

**SOURCE:** Notes are generated once and appended. There is no update when later trajectories contradict, refine, or supersede a note. Pooled artifacts validate note prompt version only when loading an upstream artifact at `memory_modules/rag.py:778-819`; the active memory itself is still an append-only pool.

### Agentic steps

There is no query-time agent. The indexing pipeline performs extensive model work: screenshot-heavy note generation, optional repair, and multiple embedding batches.

### Prompt dependencies

- Shared note-generation and repair prompts: `memory_modules/support.py:15-60`.
- Note user-message construction and screenshot inclusion: `memory_modules/agentrunbook_r.py:2542-2589`.
- Qwen controller defaults and embedding instruction: `memory_modules/agentrunbook_r.py:41-58`.
- Note fallback behavior: `memory_modules/agentrunbook_r.py:2604-2666`.

### Official measured evidence

**PAPER-COPIED:** Small `51.0 accuracy / 0.2 s`; medium `45.9 / 0.3 s` at `leaderboard/compute_lafs.py:37` and `leaderboard/compute_lafs.py:43`. The values are described as copied from the paper at `leaderboard/compute_lafs.py:27-33`; no raw run files are present.

### Clear strengths

- Very low query latency after expensive indexing.
- Combines concise reusable workflow/hint notes with exact raw evidence.
- Treats failed runs as useful hints rather than pretending they succeeded; see `memory_modules/support.py:31-38`.
- Strong benchmark performance per latency among source-indexed methods.

### Costs/failure modes

- Indexing performs one multimodal model call per trajectory, plus repair calls, and sends every screenshot.
- Notes can be stale or contradictory across many trajectories.
- Note order ahead of raw evidence can starve exact evidence under truncation.
- Three separate query-embedding requests are used for raw, procedure, and hint pools.
- `support.py` note parsing validates shape, not factual correctness.
- Indexing costs are outside the published query-latency measure.

### Transferable to Gradus

The strongest transferable idea is two-tier memory: a compact derived note with provenance plus an evidence pointer back to raw state(s). Mneme `MemoryRecord` values already carry evidence references, revisions, and lifecycle state; representation kind and finer-grained validity metadata remain planned Phase O work.

The missing piece is not another note format; it is a first-class raw trajectory/action/observation store that lets a recalled fact reopen exact evidence. Implement this before adding screenshot-heavy extraction.

### Benchmark-only

- The Qwen note prompt and screenshot-every-state policy.
- Two fixed note types per trajectory.
- Top-3 per note type and top-6 raw slices.
- Haystack-local indexing outside the latency score.

## `agentrunbook_r`

### Actual write path

**SOURCE:** AgentRunbook-R is an append-only multi-pool index selected at `evaluation/run_eval.py:205-225`. Its insert path is at `memory_modules/agentrunbook_r.py:1898-1976`.

For each trajectory it builds:

- Raw state slices, one per state, at `memory_modules/agentrunbook_r.py:2519-2540`.
- Per-transition event entries. Events are generated from the goal, full action trace, target pre/post AXTree and screenshot, with timeout fallback, repair, and deterministic fallback; see `memory_modules/agentrunbook_r.py:2696-2969`.
- One procedure note and one hint note from the all-state, all-screenshot note request; see `memory_modules/agentrunbook_r.py:2542-2694`.
- Normalized embeddings over raw AXTree text, event descriptions, and note text at `memory_modules/agentrunbook_r.py:2034-2070`.

Artifacts can be persisted per trajectory and reused from a pool. Artifact signatures include schema, model, embedding settings, and prompt content/versions at `memory_modules/agentrunbook_r.py:1988-2152`; reuse validates trajectory fingerprint and signature at `memory_modules/agentrunbook_r.py:2213-2301`.

### Retrieval/read path

**SOURCE:** Query is question-text-only; `query_image` is discarded at `memory_modules/agentrunbook_r.py:1333-1340`.

1. A controller LLM rewrites the question into up to five raw-state queries, one event query, and one note query; see `memory_modules/agentrunbook_r.py:1222-1231`, `memory_modules/agentrunbook_r.py:1333-1397`, and the prompt at `memory_modules/agentrunbook_r.py:126-182`.
2. Malformed planner output gets one repair call and then falls back to using the original question for all pools; see `memory_modules/agentrunbook_r.py:1345-1358` and `memory_modules/agentrunbook_r.py:1390-1397`.
3. Raw queries each retrieve top-6, then merge under a global budget of 6 and a per-query cap; event top-6 and note top-3 per type are retrieved at `memory_modules/agentrunbook_r.py:1399-1493`.
4. Optional LLM reranking is implemented at `memory_modules/agentrunbook_r.py:1599-1666`, but disabled in the released config at `evaluation/memory_configs/agentrunbook_r.json:33-40`.

### Context construction

**SOURCE:** Without reranking, context order is notes, events, then raw states at `memory_modules/agentrunbook_r.py:1233-1243`.

- Notes: titles, descriptions, content, score, rank, trajectory ID at `memory_modules/agentrunbook_r.py:1746-1781`.
- Events: transition text plus pre-state and post-state screenshots at `memory_modules/agentrunbook_r.py:1783-1828`.
- Raw states: full trajectory action sequence, local actions, selected AXTree states, and center screenshot at `memory_modules/agentrunbook_r.py:1830-1896`.

### Lifecycle/conflict handling

**SOURCE:** Duplicate trajectory IDs raise and existing directories are never overwritten at `memory_modules/agentrunbook_r.py:1904-1916`. New notes/events are appended without cross-trajectory revision or supersession.

There is a notable reload risk: loaded-memory reconciliation permits controller, embedding, query, and retrieval config changes at `memory_modules/agentrunbook_r.py:625-649`, while its non-query compatibility signature checks only `index_params` at `memory_modules/agentrunbook_r.py:894-902`. Changing the embedding model in a requested config can therefore be accepted while the saved embedding matrices remain in the old vector space.

### Agentic steps

- Index-time: one planner-like LLM call per transition for event descriptions, plus one trajectory-level note call, embeddings, optional repairs, and fallbacks.
- Query-time: one controller call for query decomposition; optional one controller call per non-empty rerank block.
- No shell/file-system agent.

### Prompt dependencies

- Query generation, repair, examples, and schema: `memory_modules/agentrunbook_r.py:103-182`.
- Rerank prompts: `memory_modules/agentrunbook_r.py:184-217`.
- Event generation and repair prompts: `memory_modules/agentrunbook_r.py:219-264`.
- Shared note prompt: `memory_modules/support.py:15-60`.
- Model, embedding, thresholds, and prompt versions: `memory_modules/agentrunbook_r.py:41-94`.

### Official measured evidence

**PAPER-COPIED:** Small `58.6 accuracy / 26.9 s`; medium `57.0 / 25.8 s` at `leaderboard/compute_lafs.py:39` and `leaderboard/compute_lafs.py:45`.

### Clear strengths

- Explicit separation of raw evidence, transition events, procedures, and hints.
- Query decomposition can target different evidence granularities.
- Screenshots are retained for dynamic before/after evidence.
- Deterministic fallbacks cover planner, repair, timeout, and reranking failures.
- Artifact signatures make offline pool reuse more auditable than plain file symlinks.

### Costs/failure modes

- Expensive indexing: a model call per transition plus a multimodal call per trajectory and embeddings for every pool.
- At query time, the LLM planner contributes substantial latency and introduces parse/repair failure paths.
- Old notes/events are never retracted when new evidence conflicts.
- Query image is ignored.
- The reload signature does not bind embedding/model compatibility at `memory_modules/agentrunbook_r.py:894-902`.
- Notes/events precede raw evidence, so prefix truncation can remove exact source evidence first.
- Many prompt versions and artifact schema checks create maintenance and cache-invalidation cost.

### Transferable to Gradus

- Split evidence by granularity: session fact, state slice, transition, procedure, and gotcha.
- Use query decomposition only after a strong single-query baseline.
- Preserve screenshots/pointers with the derived claim.
- Version derived artifacts by source fingerprint, prompt, and model.

These belong as staged retrieval and provenance features, not as four independent embedded pools copied into Gradus core.

### Benchmark-only

- Per-UI-transition event generation.
- Qwen-specific planner/repair/rerank prompts.
- Fixed top-k and merge budgets.
- Haystack artifact pools and the benchmark's query-latency accounting.

## `codex`

### Actual write path

**SOURCE:** Codex materializes each trajectory into a file-system workspace and writes an index plus haystack manifest; it does not build a semantic index. See `evaluation/run_eval.py:228-245` and `memory_modules/codex.py:551-588`.

Duplicate trajectory IDs are idempotent: an already inserted ID returns without appending again at `memory_modules/codex.py:565-568`. The index and manifest are rewritten on each successful insert at `memory_modules/codex.py:698-720`.

### Retrieval/read path

**SOURCE:** The backend creates a per-query sandbox with `question.json`, `INSTRUCTION.md`, symlinked trajectories, index, and manifest at `memory_modules/codex.py:904-930`. It invokes an external Codex binary with `codex exec`, model/reasoning settings, and output paths at `memory_modules/codex.py:759-779`.

The external agent explores the workspace and must write:

- `memory_markdown`
- up to 20 total trajectory state spans

The output schema and budget are defined at `memory_modules/codex.py:54-95` and validated at `memory_modules/codex.py:155-252`. Missing/invalid output is retried up to three times, then an empty context is returned; see `memory_modules/codex.py:615-656`.

**BLACK-BOX:** The exact internal tool loop, prompts, command choices, screenshot handling, and stopping policy of the Codex binary are not in this repository. Only the launch command and its contract are source-visible.

### Context construction

**SOURCE:** Valid spans are expanded by the harness-side backend into:

- the agent's Markdown analysis;
- a span list;
- per-span goal/action headers;
- selected state text and AXTree;
- selected screenshots.

See `memory_modules/codex.py:845-902`. Invalid trajectory IDs or out-of-range spans are recorded and omitted at `memory_modules/codex.py:801-843`.

### Lifecycle/conflict handling

**SOURCE:** Duplicate IDs are idempotent. There is no update/delete/conflict operation on trajectory content. The persisted state is a file tree plus index. For non-shared questions, the harness can later remove trajectories not cited in `trajectory_spans_valid` at `evaluation/harness.py:713-746`.

### Agentic steps

- One autonomous Codex subprocess per query attempt.
- Default `gpt-5.4-mini`, reasoning `xhigh`, 1,800-second timeout, up to three attempts; see `memory_modules/codex.py:38-44` and `evaluation/run_eval.py:95-99`.
- The agent is instructed to inspect files, avoid direct answering, keep spans small, and write valid JSON; see `memory_modules/codex.py:54-95`.

### Prompt dependencies

- Initial task prompt: `memory_modules/codex.py:46-53`.
- Detailed output and budget instructions: `memory_modules/codex.py:54-95`.
- Domain reader prompt remains harness-owned at `evaluation/harness.py:71-90`.
- The experiment depends on Codex v0.117.0 and common tools such as `rg` and `find`, per `README.md:103-107` and `README.md:151-159`.

### Official measured evidence

**PAPER-COPIED:** Small `69.9 accuracy / 177.2 s`; medium `68.7 / 185.8 s` at `leaderboard/compute_lafs.py:38` and `leaderboard/compute_lafs.py:44`.

### Clear strengths

- Strong autonomous evidence search without a prebuilt semantic index.
- Can follow cross-file, cross-state, and contradictory evidence more flexibly than top-k RAG.
- Structured span output preserves exact evidence and controls context size.
- Works on arbitrarily documented file layouts if the agent chooses good commands.

### Costs/failure modes

- Very high query latency and paid model usage.
- The query-time agent can churn, over-explore, time out, or emit invalid JSON.
- The 20-state cap can omit breadth.
- The command uses `--dangerously-bypass-approvals-and-sandbox` at `memory_modules/codex.py:760-767`, so an agent executing commands inside untrusted trajectory content is a prompt-injection and host-access risk.
- There is no deterministic retrieval floor or semantic cache.
- The external CLI's behavior is non-hermetic and black-box.
- Context expansion can be large when the agent cites many images or states.

### Transferable to Gradus

- Treat agentic retrieval as an optional evidence scout, not the default memory interface.
- Give it a read-only, bounded retrieval workspace and structured span output.
- Validate trajectory/state references before expansion.
- Bound total evidence and preserve exact source pointers.

Gradus already has sandboxed execution and permissioned tools, so an adapted scout should use those controls rather than a bypass flag.

### Benchmark-only

- Full Codex CLI subprocess and model settings.
- The exact no-retrieval `INSTRUCTION.md`.
- Per-haystack file-tree materialization.
- Query-time latency that includes an entire coding-agent session.

## `agentrunbook_c`

### Actual write path

**SOURCE:** C inherits the Codex file-tree and index write path at `memory_modules/agentrunbook_c.py:48-66`. Its only new durable artifacts are deterministic trajectory summaries.

On the first query attempt it renders two Markdown files across the whole workspace:

- `TRAJECTORY_SUMMARY_CONCISE.md`
- `TRAJECTORY_SUMMARY_FULL.md`

The cache check, renderer subprocess, and error handling are at `memory_modules/agentrunbook_c.py:114-202`. The renderer sorts trajectories by start URL and includes goal, outcome, state count, and annotated actions at `memory_modules/assets/agentrunbook_c/scripts/render_trajectory_summary.py:159-243`.

### Retrieval/read path

**SOURCE:** C retains the Codex subprocess loop, but changes the prompt and sandbox:

- It writes the detailed C instruction template into the sandbox at `memory_modules/agentrunbook_c.py:219-225`.
- It renders/loads the trajectory summaries before launching the agent at `memory_modules/agentrunbook_c.py:226-253`.
- It exposes one focused helper, `inspect_trajectory.py`, at `memory_modules/agentrunbook_c.py:107-112`.
- The agent is told to triage, shortlist from summaries, inspect only selected trajectories/states/spans, and preserve exact evidence; see `memory_modules/assets/agentrunbook_c/INSTRUCTION.md:63-93`.

The helper supports compact trajectory summaries, one state, a contiguous span, and regex matching at `memory_modules/assets/agentrunbook_c/scripts/inspect_trajectory.py:21-89` and `memory_modules/assets/agentrunbook_c/scripts/inspect_trajectory.py:243-355`.

**BLACK-BOX:** The Codex binary still chooses which summary terms, trajectories, and helper calls to use. That policy is not source-visible.

### Context construction

**SOURCE:** After Codex returns `memory_markdown` and valid spans, C uses the inherited Codex expansion at `memory_modules/codex.py:845-902`: analysis text, span list, selected AXTree, and screenshots.

### Lifecycle/conflict handling

**SOURCE:** Trajectory writes and duplicate ID behavior are inherited from Codex. Summary files are cached solely by existence at `memory_modules/agentrunbook_c.py:123-146`; there is no source fingerprint, prompt-version check, or invalidation. That is safe only for an immutable workspace.

The prompt mentions a `procedure_notes/` directory at `memory_modules/assets/agentrunbook_c/INSTRUCTION.md:29-31`, but this backend creates only summaries and a helper in `memory_modules/agentrunbook_c.py:107-202`; no C code path populates `procedure_notes/`.

### Agentic steps

1. Deterministic full-workspace summary generation.
2. Codex triage using concise/full summaries.
3. Targeted helper inspection of candidate trajectories/states.
4. Structured span selection.
5. Harness expansion of selected raw evidence.

### Prompt dependencies

- Full workflow and quality rules: `memory_modules/assets/agentrunbook_c/INSTRUCTION.md:1-93`.
- Query-level Codex prompt: `memory_modules/agentrunbook_c.py:36-45`.
- Summary rendering and action annotation: `memory_modules/assets/agentrunbook_c/scripts/render_trajectory_summary.py:45-148` and `memory_modules/assets/agentrunbook_c/scripts/render_trajectory_summary.py:180-243`.
- Focused helper behavior: `memory_modules/assets/agentrunbook_c/scripts/inspect_trajectory.py:243-355`.

### Official measured evidence

**PAPER-COPIED:** Small `74.9 accuracy / 108.3 s`; medium `70.1 / 139.9 s` at `leaderboard/compute_lafs.py:40` and `leaderboard/compute_lafs.py:46`. It is the highest-accuracy released baseline in both tiers.

### Clear strengths

- Deterministic summaries reduce expensive blind search.
- Progressive disclosure is explicit: summary -> shortlist -> helper -> exact span.
- Exact span expansion keeps final context evidence-focused.
- The strongest official accuracy-latency point of the released baselines.
- Summary generation is cheap relative to an extra model call.

### Costs/failure modes

- It still uses a high-latency, paid Codex CLI with sandbox bypass.
- Summary generation happens inside `query` and therefore contributes to the first query's measured memory latency.
- Summary files have no content/version hash and can become stale if the workspace changes.
- The full summary can itself become large for hundreds of trajectories.
- The agent can over-explore despite instructions.
- Prompt injection through trajectory text remains a risk.
- The prompt references an unpopulated `procedure_notes/` capability.

### Transferable to Gradus

This is the clearest transferable agentic architecture:

1. Build a compact, deterministic session/action index.
2. Retrieve or shortlist with cheap local search.
3. Let an agent inspect selected raw evidence.
4. Return exact evidence pointers with total-size bounds.

Mneme implements the raw evidence store. A deterministic compact trajectory
index remains a Phase K/L candidate rather than an accepted feature.
The remaining work is validation and usability: summary-first inspection,
bounded exact-span reading, and paired measurement of whether navigation improves
evidence accuracy without excessive token cost.

### Benchmark-only

- Domain-specific `INSTRUCTION.md` wording.
- Codex CLI and model settings.
- The full-workspace summary format.
- The benchmark-specific helper interface and query-time agent budget.

## `agentrunbook_c_v2`

### Actual write path

**SOURCE:** With online learning disabled, V2 inherits C's file-tree write path and summary artifacts through `AgentRunbookC` at `memory_modules/agentrunbook_c_v2.py:91-139`. There is no new trajectory index or semantic store.

### Retrieval/read path

**SOURCE:** V2 replaces the Codex CLI launch with the OpenAI Agents SDK runner at `memory_modules/agentrunbook_c_v2.py:345-402`. It keeps C's sandbox setup, instruction template, summaries, helper, output schema, span validation, and context expansion at `memory_modules/agentrunbook_c_v2.py:404-603`.

The SDK agent gets only two tools:

- shell
- apply-patch

They are constructed at `memory_modules/oai_agents_sdk.py:172-199`. No `view_image` tool exists. The launch script explicitly warns that V2 omits image viewing and that screenshot-grounded items may depend on text/AXTree evidence at `evaluation/scripts/run_agentrunbook_c_v2.sh:22`.

**BLACK-BOX:** The OpenAI model's tool selection, reasoning, and stopping behavior are external. The checked-in runner controls tools, prompt, turn limit, and timeout, but not model internals.

### Context construction

**SOURCE:** V2 inherits C/Codex context construction: agent Markdown plus selected spans expanded to state text, AXTree, and screenshots at `memory_modules/codex.py:845-902`. The agent itself cannot view those screenshots during retrieval because only shell/apply-patch are exposed.

### Lifecycle/conflict handling

**SOURCE:** Trajectory and summary lifecycle are inherited from C. Query attempts and output handling are at `memory_modules/agentrunbook_c_v2.py:404-603`. If online learning is enabled, the shared strategy lifecycle is added; when disabled, V2 is still an append-only file workspace.

### Agentic steps

- SDK agent reads summaries and invokes shell/apply-patch tools.
- Shell commands execute through `/bin/bash` at `memory_modules/oai_agents_sdk.py:238-248`.
- The shell tool has `needs_approval=False` at `memory_modules/oai_agents_sdk.py:180-190`.
- Apply-patch is rooted to the sandbox, but shell commands are not path-confined by the executor.
- Model settings disable parallel tool calls at `memory_modules/oai_agents_sdk.py:779-793`.
- Default script reasoning is `medium`, not `xhigh`; see `evaluation/scripts/run_agentrunbook_c_v2.sh:10-11` and the fixed timeout mapping at `evaluation/run_eval.py:31-35`.

### Prompt dependencies

- Inherited C instruction template: `memory_modules/assets/agentrunbook_c/INSTRUCTION.md:1-93`.
- SDK system prompt is a Codex-like file-system-agent prompt at `memory_modules/oai_agents_sdk.py:33-69`.
- Optional learned-strategy appendix is injected only when online learning is enabled at `memory_modules/agentrunbook_c_v2.py:138-157`.
- The user prompt remains the C query prompt at `memory_modules/agentrunbook_c.py:36-45`.

### Official measured evidence

No V2 point appears in `leaderboard/compute_lafs.py:35-47`. `README.md:27-28` contains only a news link, which is **README-ONLY** for this audit; no local score or run artifact supports it.

### Clear strengths

- Tool execution and model calls are explicit in source instead of delegated to the Codex CLI.
- Per-tool-call duration, return code, truncation, usage, and timeout metadata are recorded at `memory_modules/oai_agents_sdk.py:467-493` and `memory_modules/oai_agents_sdk.py:677-701`.
- It retains C's progressive summary -> inspect -> span workflow.
- The runner is easier to instrument than the black-box CLI path.

### Costs/failure modes

- Paid OpenAI Responses API/WebSocket usage is required by `memory_modules/oai_agents_sdk.py:704-724` and `memory_modules/oai_agents_sdk.py:799-833`.
- Its external model calls are unmeasured in the repository's public frontier.
- No image-viewing tool makes screenshot-grounded memory structurally weaker unless the agent shells out to an unstated image path.
- Shell runs on the host context behind a working directory; this is process discipline, not isolation.
- Untrusted repository content can inject commands into a no-approval shell.
- `/bin/bash` is a platform assumption, despite shell execution being a core tool.
- The package config exports only C assets at `pyproject.toml:29-30`; online-learning assets at `memory_modules/agentrunbook_online_learning.py:18-20` are not listed as package data, which can break a non-editable installation.
- The official accuracy is absent, so replacing the CLI should not be treated as an improvement without a paid paired evaluation.

### Transferable to Gradus

- Explicit tool-call and token accounting.
- A provider-neutral internal agent loop, not the OpenAI-specific SDK layer.
- Structured span output and post-hoc evidence validation.
- Summary-first progressive disclosure.

Do not transfer the no-approval shell or provider-specific Responses transport into Gradus core.

### Benchmark-only

- OpenAI Agents SDK runtime and websocket transport.
- C-specific summary/instruction/helper prompts.
- Model and reasoning defaults.
- The unmeasured V2 operating point.

## `agentrunbook_c_v2` with Online Learning

### Actual write path

**SOURCE:** Online learning is a post-query write to one run-level Markdown strategy file, not a write to the trajectory memory. The file starts from `LEARNED_RETRIEVAL_STRATEGY_SKELETON.md` and is managed at `memory_modules/agentrunbook_online_learning.py:18-21` and `memory_modules/agentrunbook_online_learning.py:448-468`.

After a successful query, `post_query_hook` runs a second Codex CLI process to edit the strategy file; see `memory_modules/agentrunbook_c_v2.py:605-675` and `memory_modules/agentrunbook_online_learning.py:638-877`. The consolidation agent is launched with `codex exec --ephemeral` and a fixed task prompt at `memory_modules/agentrunbook_online_learning.py:214-236`.

### Retrieval/read path

**SOURCE:** Before each query, the strategy file is copied into the sandbox read-only at `memory_modules/agentrunbook_online_learning.py:470-515`. When enabled, V2 adds a prompt suffix and a detailed learned-strategy appendix at `memory_modules/agentrunbook_c_v2.py:34-88` and `memory_modules/agentrunbook_c_v2.py:138-157`.

The agent is instructed to use learned rows as search leads, not answer evidence. Prior evidence status is explicitly framed as provenance for the old task, not proof for the current question; see `memory_modules/agentrunbook_c_v2.py:44-87`.

### Context construction

**SOURCE:** Final context construction remains C/Codex span expansion. The learned strategy can influence search, but its content is not automatically inserted into the final reader memory context. The appendix requires dropping rejected notes and including only currently verified evidence at `memory_modules/agentrunbook_c_v2.py:73-87`.

### Lifecycle/conflict handling

**SOURCE:** This is the most developed lifecycle in the repository.

- Learning is sequential and the harness rejects more than one prompt-build worker when enabled; see `evaluation/harness.py:1086-1092` and `evaluation/run_eval.py:275-278`.
- Query-phase edits to the sandbox strategy are restored; see `memory_modules/agentrunbook_online_learning.py:556-598`.
- Consolidation snapshots before/after state, validates required sections and table headers, blocks changes to the sandbox output/strategy and source asset, and restores on failure; see `memory_modules/agentrunbook_online_learning.py:712-817`.
- The consolidation policy defaults to no edit and requires evidence status, narrow applicability, a "do not reuse if" guard, and cited provenance; see `memory_modules/assets/agentrunbook_online_learning/CONSOLIDATE_STRATEGY.md:9-16`, `memory_modules/assets/agentrunbook_online_learning/CONSOLIDATE_STRATEGY.md:149-175`, and `memory_modules/assets/agentrunbook_online_learning/CONSOLIDATE_STRATEGY.md:232-263`.
- The resulting file is copied into saved memory state at `memory_modules/agentrunbook_online_learning.py:890-912`.

### Agentic steps

1. Query agent reads the prior strategy snapshot.
2. Query agent searches current trajectories and writes the evidence result.
3. A second Codex agent reads the query trace/output, applies the admission policy, and edits the strategy file.
4. Validation either promotes the edit or restores the previous strategy.

### Prompt dependencies

- Query-side strategy instructions: `memory_modules/agentrunbook_c_v2.py:34-88`.
- Consolidation instruction: `memory_modules/assets/agentrunbook_online_learning/CONSOLIDATE_STRATEGY.md:1-318`.
- Strategy schema and guardrails: `memory_modules/assets/agentrunbook_online_learning/LEARNED_RETRIEVAL_STRATEGY_SKELETON.md:1-49`.
- Consolidation task prompt: `memory_modules/agentrunbook_online_learning.py:214-236`.

### Official measured evidence

No online-learning point appears in `leaderboard/compute_lafs.py:35-47`. The repository contains no ablations for online learning on/off, question-order effects, strategy-file growth, or consolidation cost. Any effectiveness claim is currently unsupported by checked-in measurement.

### Clear strengths

- Ambitious attempt to learn retrieval heuristics without storing final answers.
- Strong provenance/status vocabulary and conservative no-op bias.
- Snapshot, validation, and rollback are materially better than blind self-editing.
- Distinguishes navigation hints from reusable evidence and forbids automatic answer reuse.
- Consolidation runs after the reader context has already been fixed, reducing direct query contamination.

### Costs/failure modes

- Each query adds a second paid coding-agent run; the cost is outside `memory_query_avg_seconds` and outside the online-learning metric because only query time is scored.
- Strategy evolution is sequential and order-dependent. Shuffling question order can change both the strategy file and later retrieval behavior.
- The freeform Markdown agent memory can accumulate duplicates, stale scopes, and contradictions; validation checks structure, not truth.
- A no-op or failed consolidation may silently leave future behavior unchanged.
- The runner is Codex-specific, uses sandbox bypass, and depends on apply-patch behavior not fully controlled by the repository.
- The strategy file is run-global and not represented as structured records with revisions, confidence, validity, or scope.
- The non-editable package-data omission can make this mode fail before consolidation starts.

### Transferable to Gradus

High-value concepts:

- Generate memory candidates after a completed session.
- Require evidence provenance, narrow applicability, and a do-not-reuse guard.
- Default to no write.
- Snapshot before mutation and roll back invalid updates.
- Never let retrieval notes bypass current evidence verification.

These concepts fit Mneme as a background Dreaming candidate-generation pipeline. Candidates still pass through the storage, revision, lifecycle, security, and application gates; the final authority boundary remains in the owning harness. They should not be implemented as an immediately authoritative file freely rewritten by another LLM.

### Benchmark-only

- The whole "learn across the benchmark question stream" setup.
- Exact evidence-status taxonomy and consolidation prompts.
- Per-query Codex consolidation and question-order-dependent adaptation.
- Any implied score improvement, because none is checked in.

## Cross-Baseline Findings

### Lifecycle

No baseline implements semantic update or conflict resolution over trajectory memory. The dominant strategies are:

- no-op or append-only (`no_retrieval`, RAG, AgentRunbook-R);
- ID-based dedupe by rejection or idempotent return (Codex family);
- harness compaction after a query for non-shared workspaces.

This remains a major gap for Mneme. It already has revisions, content hashes, tombstones, and explicit lifecycle states, but conflict detection, `valid_until`, `last_verified_at`, and evidence-hash-driven stale marking are still Phase O work.

### Context economics

- RAG selects top-k then renders potentially large raw slices.
- AgentRunbook-R adds planner/reranker calls but still performs one-shot top-k after planning.
- Codex/C/V2 trade query-time agent tokens for adaptive search and exact spans.
- Online learning adds another agent call after a successful query.

The harness's prefix truncation means context ordering is a real semantic choice, not presentation detail. Evidence-first, token-budgeted rendering should be explicit and tested.

### Measurement

The official numbers do not decompose:

- indexing/insertion time;
- planner/reranker calls;
- prompt-building time;
- post-query online learning;
- token cost;
- strategy growth;
- robustness to question order;
- conflict/update behavior.

Only `memory_query_avg_seconds` enters the leaderboard at `leaderboard/README.md:29-33`. That makes cheap-query/expensive-index methods look favorable and makes the second online-learning agent free in latency terms.

### Safety

- Codex and online learning use `--dangerously-bypass-approvals-and-sandbox`; see `memory_modules/codex.py:760-767` and `memory_modules/agentrunbook_online_learning.py:220-235`.
- AgentRunbook-C V2 exposes a shell with no approvals at `memory_modules/oai_agents_sdk.py:180-190`.
- The benchmark repository treats trajectory content as data, but an autonomous agent can execute commands while reading that content.

Mneme should not adopt these execution choices. Permissioned tools, sandbox
backends, and worktree isolation belong to the harness. The transferable part
for Mneme is bounded retrieval and exact evidence access, not bypass.

### Documentation and packaging

- README baseline and reproduction lists lag behind the implemented C V2 method at `README.md:70-78` and `README.md:161-176`.
- C V2 has no checked-in config JSON; it is constructed in `evaluation/run_eval.py:246-262`.
- `pyproject.toml:29-30` includes C assets but omits online-learning assets, despite runtime requirements at `memory_modules/agentrunbook_online_learning.py:18-20`.
- C's prompt references `procedure_notes/`, but C's source does not populate it.

These are reproducibility and deployment gaps, not evidence that the mechanisms fail in the paper setup.

## Transfer Decision Summary

| Mechanism | Transfer to Gradus | Reason |
|---|---|---|
| Memory-off baseline | Yes, as an evaluation mode | Clean control; no core architecture |
| Raw evidence pointers and span expansion | Yes | Fits provenance, context budgeting, and existing fact evidence refs |
| Separate derived notes plus raw evidence | Yes | Strong two-tier memory pattern, but requires raw trajectory lineage |
| Per-state embeddings | Conditional | Useful only after a compact index and storage budget exist |
| Query decomposition | Conditional | Add after strong single-query retrieval; measure token/latency cost |
| LLM reranking | Conditional | Useful bounded selector, not a default dependency |
| Deterministic trajectory summary | Yes | Cheap progressive-disclosure index |
| Autonomous Codex shell agent | No as core; optional read-only scout only | Cost, safety, non-hermetic behavior, and bypass risk |
| OpenAI Agents SDK runner | No | Provider-specific transport; ideas are transferable, implementation is not |
| AgentRunbook-C V2 online strategy Markdown | No as authoritative memory | Replace with typed candidates, evidence, approvals, revisions, and scopes |
| Paper LAFS frontier values | Evidence only | No raw run artifacts; several public methods have no measured point |

The practical Mneme sequence implied by the source audit is:

1. Add durable raw trajectory/action/observation lineage with stable evidence pointers.
2. Add a compact session/action/goal index for progressive disclosure.
3. Represent extracted procedures, gotchas, and facts as `MemoryRecord` values with evidence references and lifecycle metadata.
4. Keep retrieval lexical-first, then evaluate vector or agentic expansion as an adapter.
5. Add post-session consolidation as asynchronous candidate generation behind existing write policy and conflict gates.
6. Measure insertion, retrieval, post-query consolidation, tokens, latency, and question-order effects separately.

# Cross-Benchmark Memory Baseline Synthesis

Date: 2026-11-29

This is the current cross-benchmark decision document. The detailed
LongMemEval-V2 source audit remains in this directory; the other benchmark
findings are summarized here because their earlier standalone reports have been
superseded.

- `LongMemEval-V2-Baselines.md`

It separates mechanisms that could be inspected in source from services,
packages, and benchmarks that are only visible through wrappers or papers.

## Availability And Evidence

| Benchmark | Public benchmark code | Public baseline code | Public result artifacts | What can honestly be claimed |
|---|---|---|---|---|
| LongMemEval-V2 | Yes | Yes for RAG, AgentRunbook-R, Codex/C/V2 adapters | No per-question outputs for paper frontier | Official code behavior and paper-copied frontier values |
| MemoryArena | Yes, preview code | White-box for long context, BM25/dense RAG, ReasoningBank; vendored MemoRAG; wrappers for others | No checked-in empirical result set | Implemented mechanisms, not leaderboard superiority |
| DolphinBench | Yes | Harness and adapters public; provider internals black-box | 13 published configuration results and traces | Complete-configuration performance on the released slice |
| MemDev-Bench | No benchmark-specific release found | No official adapters found | Paper only | Paper-reported results and described protocol |
| PULSE | No benchmark-specific release found | HERB ReAct scaffold public; PULSE adapters not public | Paper only | Paper-reported results and paper-described lifecycle/oracles |

Important limitations:

- LongMemEval-V2's checked-in frontier is hard-coded from the paper rather than
  regenerated from checked-in run artifacts.
- MemoryArena's repository is a preview; several advertised configurations are
  absent or do not pass parameters into the adapter.
- DolphinBench compares complete model/harness/memory configurations. Its
  ranking is not an isolated memory-algorithm ranking.
- MemDev-Bench and PULSE cannot be reconstructed from papers and then called
  official benchmarks.

## Mechanisms Worth Absorbing

### 1. Durable Raw Process Evidence

Evidence:

- LongMemEval-V2 materializes `trajectory.json`, ordered states, actions,
  thoughts, outcomes, and screenshot pointers before derived notes or summaries.
- MemDev-Bench reports that `FullTraj` reduces agent steps and output tokens
  while using more input tokens.
- PULSE's state oracle materially exceeds its citation oracle, showing that
  evidence retrieval and project-state reconstruction are separate problems.

Decision:

- Add a durable raw trajectory/action/observation store to Gradus.
- Store stable pointers such as session, step, tool call, action, observation,
  outcome, test result, and timestamp.
- Derived `MemoryRecord` records must cite those pointers.
- Do not use a compact fact as a substitute for the original evidence.

Current Mneme implementation:

- `mneme/storage/evidence.py` provides append-only evidence events.
- `mneme/index/evidence.py` indexes exact evidence events and accessibility-tree
  elements.
- `mneme/domain/models.py` keeps stable evidence references on derived records.

### 2. Compact Trajectory Index

Evidence:

- AgentRunbook-C generates deterministic concise and full trajectory summaries,
  then shortlists with the concise view before inspecting selected trajectories.
- Codex/C/V2 use summary -> focused helper -> exact span expansion.
- Claude native memory uses file-based progressive disclosure.

Decision:

- Build a deterministic trajectory index before semantic fact extraction.
- Start with goal, outcome, start URL/module, action signatures, touched
  files/entities, test outcomes, and stable evidence pointers.
- Keep the compact index generated from deterministic metadata first. Add LLM
  notes only as derived, versioned evidence.

Current Mneme position:

- Compact structural indexes exist, but summary-first navigation and its
  token/latency tradeoff still need held-out validation.

### 3. Two-Stage Retrieval

Evidence:

- LongMemEval-V2 RAG with notes retrieves procedure/hint notes and raw slices.
- AgentRunbook-R plans multiple raw-state queries, searches raw slices/events/
  notes, merges bounded candidates, and optionally reranks.
- AgentRunbook-C goes further: summary shortlist, agentic inspection, exact span.
- PULSE's best ReAct family still beats weaker memory products but trails direct
  long context and state oracles, so retrieval alone is insufficient.

Decision:

- Stage 1: retrieve a small set of trajectories/sessions.
- Stage 2: retrieve exact state/action spans inside those trajectories.
- Keep BM25/CJK as the deterministic baseline.
- Add query expansion or dense retrieval only behind a bounded adapter and only
  after the two-stage lexical path is measured.

Current Mneme gap:

- Memory FTS and Evidence event/element FTS are separate routes. There is not yet
  one unified candidate contract, cross-route RRF, or candidate budget that is
  assembled before final evidence selection.

### 4. Outcome-Conditioned Experience Extraction

Evidence:

- ReasoningBank explicitly judges trajectory success/failure, then uses separate
  extraction prompts for successful and failed trajectories.
- MemDev-Bench finds that retrieval helps line/edit recall more than file recall
  and that irrelevant or misapplied history can create Harm.
- AgentRunbook note prompts distinguish successful runs from failed-run gotchas.

Decision:

- Store success, failure, unknown, and partial outcomes as first-class metadata.
- Extract successful procedures and failed-run gotchas through different
  candidate-generation policies.
- Require evidence, confidence, scope, and an applicability condition.
- Do not let an LLM-created lesson become authoritative memory without the
  existing write policy and quality gates.

Current Mneme gap:

- Generic observation ingestion does not distinguish successful procedures from
  failed attempts.

### 5. Applicability And Lifecycle Semantics

Evidence:

- PULSE defines opening/closing times, superseded artifacts, visibility, and
  view gaps; state oracle gains remain large after controlling for citations.
- AgentRunbook online-learning policy requires evidence status, narrow
  applicability, and a "do not reuse if" condition.
- Zep exposes temporal validity intervals, though its internals are a black box.
- MemDev failure analysis identifies compatibility mismatch, scope expansion,
  and failure to revise after contradicting evidence.

Decision:

- Extend `MemoryRecord` representations with applicability and lifecycle
  metadata where needed:
  valid-from, valid-to, open/closed, applicable/inapplicable, superseded-by,
  and verification conditions.
- Reassess applicability before treating a retrieved fact as support for the
  current task.
- Keep snapshots and revisions local and inspectable.

Current Mneme gap:

- Expiry, last verification, relation supersession, and archive exist, but there
  is no general project-entity lifecycle or current-task applicability gate.

### 6. Action-Level Evaluation And Isolation

Evidence:

- DolphinBench resets app state per test, uses a copied read-only seeded memory,
  records app calls and memory calls separately, and grades actual actions.
- Distinct required actions cannot be satisfied by one reused tool call.
- The same complete configuration can rank differently across models/harnesses.

Decision:

- Adopt the evaluation contract, not the vendor memory implementations.
- Every memory condition must use a fresh `GRADUS_HOME`, read-only seeded memory,
  fresh app state, explicit write receipts, and action-level scoring.
- Report no-memory, seeded-memory, and oracle conditions separately.

Current Mneme position:

- `bench/memory_ab.py` already supports isolated on/off homes.
- Action-level and provider-receipt evaluation still need a DolphinBench adapter.

## Conditional Mechanisms

| Mechanism | Decision | Reason |
|---|---|---|
| Dense embedding retrieval | Conditional | Useful only after compact indexing; current MemoryArena implementation is brute-force and benchmark-dependent |
| LLM query planning | Conditional | AgentRunbook-R supports the idea, but token/latency cost must be measured |
| LLM reranking | Conditional | Useful bounded selector, not a default dependency |
| MemoRAG clue generation | Conditional | Query-expansion concept is useful; implementation has dead config and hidden LLM calls |
| Deterministic recency window | Control only | Useful last-N baseline, not durable memory |
| Memory-type taxonomy | Metadata only | Mirix demonstrates categories, but its internals are a hosted black box |

## Rejected Mechanisms

- Per-state embedding fan-out as the first Gradus index.
- Append-only vector/JSONL stores without revisions or conflict handling.
- Hosted service as the canonical memory copy.
- LLM self-judging when the harness already has deterministic task outcomes.
- Autonomous coding-agent retrieval with sandbox bypass as a core dependency.
- Freeform self-edited Markdown as authoritative long-term memory.
- Reconstructing MemDev-Bench or PULSE from paper descriptions and calling the
  result official.
- Copying provider-specific ingestion or plugin behavior into `mneme`.

## Mneme Current Position

Mneme is already stronger than the audited local baselines in:

- append-only evidence separated from derived Markdown records;
- revisions, tombstones, and explicit lifecycle states;
- atomic file-backed storage and SQLite indexes;
- stable evidence references and bounded exact reads;
- low-authority Bootstrap and model-controlled memory search;
- fail-open read and fail-closed write behavior.

The raw evidence plane and compact indexes now exist. The remaining
architectural gap is evidence assembly and applicability-aware reuse: retrieved
candidates must be deduplicated, expanded against exact anchors, checked for
current validity, and verified against the current task before being treated as
support.

## Recommended Next Sequence

1. Finish Phase J by stabilizing evidence presentation on repeated held-out
   questions.
2. Build one unified candidate contract and fuse lexical/semantic routes in
   Phase K.
3. Assemble and deduplicate exact evidence before final top-k selection in
   Phase L.
4. Add validity, verification, and representation-kind governance in Phase O.
5. Add scope-level consolidation and long-lived representations in Phase P.
6. Repeat held-out comparisons before accepting any ranking or presentation
   change.

Ranking tweaks should be evaluated against the navigation layer rather than
added in isolation.

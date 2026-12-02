# AgentRunbook-C Architecture Audit

Date: 2026-11-29

Official source: `H:\bench\memory-bench\sources\LongMemEval-V2`

Revision audited: `2cc8c540bdb87fe6761629b585e727e1c4704520`

This note answers why AgentRunbook-C is the strongest released
LongMemEval-V2 baseline and which mechanisms transfer to Mneme without copying
benchmark-specific behavior or unsafe execution.

## Measured Position

The released frontier in `leaderboard/compute_lafs.py` is copied from the paper
rather than regenerated from checked-in per-question artifacts:

| Baseline | Small accuracy | Small query latency |
|---|---:|---:|
| RAG slice + notes | 51.0% | 0.2s |
| AgentRunbook-R | 58.6% | 26.9s |
| Codex | 69.9% | 177.2s |
| AgentRunbook-C | 74.9% | 108.3s |

AgentRunbook-C is not higher because it has a better embedding index. It has no
embedding index for trajectory retrieval. Its advantage is a disciplined
evidence-search harness around a strong coding-agent model.

## Actual Pipeline

```text
raw trajectory files
  -> deterministic concise/full summaries
  -> query triage
  -> small workflow-family shortlist
  -> focused trajectory helper
  -> exact state span
  -> schema validation
  -> raw-span re-expansion
  -> reader context
```

The final reader receives the retrieval agent's support analysis plus evidence
reloaded from the original trajectory files. The retrieval agent's prose is not
the final evidence authority.

## Why It Scores Higher

### 1. The navigation layer is deterministic

`render_trajectory_summary.py` creates two stable views:

- concise: one table row per trajectory with ID, goal, outcome/reward, state
  count, and start URL;
- full: goal, start URL, ordered annotated actions, and final reward.

Actions are annotated with the accessibility-tree label of the object being
acted on. This is generated from source data, not another model call. See
`memory_modules/assets/agentrunbook_c/scripts/render_trajectory_summary.py`.

This means the agent does not spend its first turns rediscovering the directory
layout, raw AXTree pages stay out of context until a trajectory is selected, and
the index is cheap to rebuild without an embedding/model dependency.

### 2. Retrieval is progressive, not top-k-at-once

The instruction requires:

```text
concise navigation
  -> full summary shortlist
  -> one focused trajectory helper
  -> one state / short span / focused match
  -> exact evidence package
```

The helper supports compact trajectory summary, exact state, contiguous span,
and focused matching. The prompt explicitly says not to run broad `rg`/`find`
over raw trajectory JSON because the returned AXTree context is too large.

This is the central difference from conventional RAG: the agent chooses a small
evidence region instead of consuming top-k raw pages before it can reason about
workflow boundaries.

### 3. The query prompt defines stopping and error behavior

`INSTRUCTION.md` contains testable search policy:

- classify the question before browsing;
- direct lookup stops after one clean supporting state;
- comparison finds one supporting trajectory per side;
- procedure questions stay within one exact workflow family;
- nearby but different fields, controls, rows, or workflows are rejected;
- missing, incomplete, or contradictory evidence must remain uncertain;
- a false premise is reported as a false premise rather than answered by
  extrapolation;
- the final package is small, normally spans of at most three states.

This reduces both under-search and over-search, which a generic tool loop does
not guarantee.

### 4. The output contract bounds the result

The retrieval agent writes:

```json
{
  "memory_markdown": "...",
  "trajectory_spans": [
    {
      "trajectory_id": "...",
      "start_state_index": 0,
      "end_state_index": 0
    }
  ]
}
```

`validate_memory_module_output_payload` validates the JSON shape and enforces a
maximum of 20 total states across spans. Optional evidence-gate fields classify
the result as directly supported, premise-contradicting, near-match-only, or
insufficient.

The important design choice is separation:

- the retrieval agent finds and packages evidence;
- the final reader answers from that evidence.

### 5. Harness-side expansion prevents unsupported citations

`CodexMemory` does not trust the agent's Markdown as evidence:

- unknown trajectory IDs are removed;
- out-of-range state indexes are removed;
- valid spans are reloaded from disk;
- the final context includes goal, start URL, full action sequence, exact state
  text, and optional screenshots;
- invalid spans are recorded in the query trace.

This makes the model cite stable `(trajectory, state range)` pointers instead of
copying evidence into prose where provenance can drift.

### 6. Each attempt is observable

Every query attempt stores the question payload, summary paths, command/model
settings, stdout/stderr, parsed JSON events, usage, duration, return code,
timeout state, output-validation status, raw/valid/invalid spans, and final
context count.

A failed search is therefore distinguishable from an invalid citation, a
timeout, or a reader error.

## What Is Baseline-Specific

Do not copy these into Gradus core:

- Codex CLI subprocesses and `--dangerously-bypass-approvals-and-sandbox`;
- benchmark-specific UI/AXTree instructions;
- benchmark start URL and screenshot assumptions;
- the exact model, reasoning effort, and timeout settings;
- treating a model-generated support note as authoritative memory;
- per-query whole-workspace summaries without invalidation for mutable content.

AgentRunbook-C is a complete retrieval harness, not just a memory backend.

## What Mneme Can Absorb

The transferable part stays inside the harness-neutral memory boundary:

- append-only evidence preserves exact event and accessibility-tree anchors;
- the main agent controls bounded search and exact reads;
- derived notes cite stable evidence references and remain revisable;
- no child Codex process, benchmark instruction file, or sandbox bypass is
  required.

Mneme does not yet have the benchmark's compact trajectory navigation or
summary -> match -> span tool sequence. Those are candidate mechanisms for the
current J/K/L plan, not implemented features. Any future index must be
rebuildable from raw evidence and must not replace exact evidence reads.

## Deliberate Differences

Mneme keeps a stricter execution boundary:

- no arbitrary shell subprocess inside memory retrieval;
- no sandbox bypass;
- no benchmark-specific instruction file;
- no automatic injection of trajectory summaries into every prompt;
- no provider-specific Agents SDK dependency;
- exact evidence remains read-only and character/step bounded.

This is a translation of the architecture, not a clone of the benchmark
baseline.

## Verification Status

No AgentRunbook-C-style navigation mechanism has been accepted into Mneme.
Current evidence remains the Phase J2 comparison plus the earlier held-out
baseline. Phase K must first define one unified candidate contract; Phase L must
then prove that bounded evidence assembly improves held-out results before this
section can claim an implemented gain.

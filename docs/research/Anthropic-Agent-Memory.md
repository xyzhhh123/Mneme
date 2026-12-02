# Anthropic Agent Memory Architecture

Date: 2026-11-29

Official source:

- [The components of agent memory](https://www.anthropic.com/research/components-of-agent-memory)
- Published: 2026-11-06

This note is based on the official article. The Zhihu article was only used as
an index to the source.

## What Anthropic Means By Agent Memory

Agent memory is knowledge gained from interactions and tasks that is retained
between sessions as context the model can read later.

It explicitly excludes:

- model weight changes;
- in-context learning inside one conversation;
- compaction summaries used to continue one session.

The distinction matters. A session transcript is raw evidence. A compaction
summary is working memory. Neither is automatically a durable, curated memory.

## Four-Layer Model

```text
transcripts
  -> memory notes
  -> memory representations
  -> injected context
```

### Transcripts

The raw record of messages, tool calls, tool results, errors, and artifacts.

- Complete and evidence-rich.
- Too noisy to inject wholesale.
- Must remain available as ground truth.
- Dreaming uses transcripts to validate notes.

### Memory Notes

Salient observations written by the model while doing work.

Examples:

- a verified rule;
- a user correction;
- a tested workaround;
- a trap discovered through failure;
- a plan or current objective that must outlive the session;
- a pointer to external knowledge.

The article treats note writing as a prediction about future need. The note is a
bet that the same distinction will matter again.

### Memory Representations

Notes organized into a structure that makes future retrieval easier:

- topic pages;
- indexes;
- linked wikis;
- task- or audience-specific collections.

Representations are not automatically better than raw search. They are useful
when tasks require synthesis, navigation, and cross-document connection.

### Injected Context

The small subset automatically loaded at session start.

The article emphasizes that this layer is scarce:

- every session pays its token cost;
- an incorrect note is repeatedly injected into future sessions;
- longer instruction files reduce adherence.

The top layer should remain small and should mostly point to deeper material.

## The Core Control Boundary

The article repeatedly demonstrates the same division:

| Decision | Correct owner |
|---|---|
| Which experience is salient | Model |
| What to write in a note | Model |
| How to organize notes into files/pages | Model, within the memory mount |
| Which representation to build | Model / dreaming agent |
| Raw transcript capture | Harness |
| Memory directory mount | Harness |
| Token and file budgets | Harness |
| Which context is injected | Harness |
| Permissions and sandbox | Harness/security layer |
| Offline correction and consolidation | Dreaming agent |

The important correction is:

> The model should be the author of memory content and organization. The harness
> should provide the writable environment, hard boundaries, budgets, and
> lifecycle.

The harness should not encode a fixed taxonomy that every useful experience must
pass through before it can be remembered.

## Steering Should Follow Model Capability

Anthropic found that telling the model what memory is for works better than
telling a strong model exactly how to use it.

CL-Bench gave each model a persistent memory directory and started every
question in a fresh session.

Stronger models:

- discovered their own learning loop;
- recorded failures, hypotheses, verification, rules, and traps;
- improved substantially when the memory directory was available;
- lost much of that gain when given a narrow rule such as “record only
  failures.”

Weaker/older models:

- often failed to read the memory directory;
- sometimes wrote untested guesses;
- needed explicit procedure such as “read memory first, then test your
  hypothesis”;
- improved substantially when given that procedure.

Design consequence:

- For frontier models: provide purpose and hard boundaries, not a rigid note
  schema.
- For weaker models: add read-before-answer and verify-before-reuse scaffolding.
- Do not hardcode the weakest model's required procedure into every model's
  memory policy.

## Salience: Little Is Usually Better

In the Pokémon Red experiment:

- Sonnet 3.7 wrote 413 memory files in 225 folders and earned one badge.
- Fable 5 used nine files in two folders plus one `global.md` and earned four
  badges.

Sonnet 3.7 stored rapidly changing game state that could be read from the screen
again. It spent entire turns reorganizing files instead of progressing.

Fable 5 stored information that could not be recovered from the current screen:

- the current goal;
- a strategy and route plan;
- tested gameplay rules;
- warnings about traps;
- rules for using memory itself.

The lesson is not “small always wins.” The lesson is:

> Memory should store information that cannot be cheaply reconstructed from the
> current environment; it should not duplicate live state.

## Dreaming

Dreaming is an offline process in which the model revisits logs and memory,
then improves the memory system.

It is distinct from compaction.

### What Dreaming Can Do

1. Correct mistakes by comparing notes with transcripts.
2. Build representations such as linked wikis and indexes.
3. Promote high-value notes into the small injected layer.
4. Push low-value or stale detail back down.
5. Fill missing pages and repair broken links.
6. Focus memory organization on a domain goal.

### Correctness Comes From Transcript Grounding

In the article's Mt. Moon example, Claude wrote that a landmark was east of the
mountain when it was west.

Without correction:

- future sessions trusted the wrong note;
- Claude repeatedly walked off the same ledge;
- it eventually gave up and turned back.

With dreaming:

- Claude compared the note with the transcript;
- found the contradiction;
- rewrote the location;
- future navigation succeeded.

Dreaming is not valuable because it summarizes more. It is valuable because it
can inspect memory backward against evidence.

### Representations Have Conditional Value

On a corpus of roughly 350,000 files and 420M tokens:

- wiki-only quality rose from 13% to 48% as dreaming scaled from 2 to 128
  sessions;
- search alone was about 53%;
- wiki plus search reached 61%;
- wiki plus search saved roughly 20,000 tokens per question.

On a multi-document merger task:

- direct search scored 73%;
- wiki-based work scored 87%.

But on tasks where a single document usually contained the answer, the wiki had
little benefit.

On one task, the generated wiki grew to 1.77 times the size of the source
material. That representation abstracted almost nothing.

Therefore:

- Wiki is a useful representation for cross-document synthesis and navigation.
- Wiki is not a universal replacement for search.
- Search plus representation is the robust default.
- Representation growth must be measured against source size and task benefit.

## Recommended Architecture For Mneme

Mneme should preserve raw evidence but stop treating one fixed record schema as
the only door into memory.

```text
session/tool transcript
  -> model-managed memory workspace
       notes/
       topics/
       wiki/
       MEMORY.md
  -> dreaming worker
       validates against transcripts
       repairs and merges
       builds/links representations
       promotes/demotes hot context
  -> small injected memory header
  -> model searches or reads deeper layers when needed
```

### What Code Should Own

- Persist transcript evidence automatically.
- Mount a dedicated memory root.
- Prevent path escape and symlink attacks.
- Enforce storage, file-count, and token budgets.
- Scan for secrets and dangerous content.
- Make transcript evidence read-only to the normal agent.
- Keep injected context bounded.
- Schedule and sandbox dreaming.
- Never let memory itself grant permissions.

### What The Model Should Own

- whether a current event is salient;
- whether to write, update, delete, or ignore a note;
- note content;
- file/page organization in the memory mount;
- links and topic structure;
- whether to consult memory before acting;
- whether a remembered claim needs live verification.

### What Typed Facts Become

Typed facts remain useful, but as a derived high-confidence representation:

```text
raw evidence
  -> model notes
  -> typed facts / wiki / index
```

They should not be:

- the only writable memory format;
- the only path from experience to future context;
- a required classification step during normal work;
- treated as current truth without source verification.

## Current Mneme Alignment

Mneme has:

- append-only transcripts/evidence and exact anchors;
- a model-writable Markdown memory workspace;
- rebuildable SQLite/FTS indexes and bounded exact reads;
- revisions, tombstones, lifecycle state, and a small Bootstrap;
- Dreaming Stage A/B, snapshots, recovery, and a memory-owned AI layer.

Mneme still lacks:

- complete scope-level consolidation and long-lived representation maintenance;
- full consumption of a model-maintained `MEMORY.md`;
- usage-aware ranking on the normal retrieval path;
- one unified candidate and evidence-assembly pipeline across memory/evidence;
- formal representation kinds, validity intervals, and verification metadata.

The remaining risk is not "the model never decides." The model already drives
search and Dreaming candidates. The risk is that some downstream organization,
ranking, and lifecycle behavior is still implicit in code rather than exposed
as one coherent, evidence-grounded memory surface.

## Adoption Sequence

1. Stabilize evidence presentation and repeated held-out evaluation in Phase J.
2. Add one unified candidate contract and cross-route ranking in Phase K.
3. Assemble, deduplicate, and exact-read evidence in Phase L.
4. Add representation kinds, validity, verification, and stale handling in
   Phase O.
5. Add scope-level consolidation and long-lived representations in Phase P.
6. Keep prompts capability-aware instead of imposing one fixed memory protocol.

## Open Questions From The Official Article

- When should the online agent write memory versus defer to dreaming?
- How often should dreaming run for fast-changing environments?
- How should verification effort be allocated across all memories?
- When does a wiki help enough to justify its maintenance cost?
- How should access frequency influence correction and promotion?
- How can transcript search remain the evidence foundation without making every
  read expensive?

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../docs/banner-dark.svg">
  <img src="../../docs/banner-light.svg" alt="Mneme" width="700">
</picture>

[![CI](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml/badge.svg)](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776ab?style=flat-square)
![License MIT](https://img.shields.io/badge/license-MIT-3da639?style=flat-square)
![Status alpha](https://img.shields.io/badge/status-alpha-f0a24a?style=flat-square)

**Evidence-led long-term memory for AI agents.**

Mneme stores what an agent should remember across sessions, then finds it again through evidence. It is a memory runtime, not the agent loop itself.

[English](en.md) · [中文](../../README.md) · [日本語](ja.md) · [한국어](ko.md) · [Español](es.md) · [Français](fr.md) · [Deutsch](de.md)

</div>

Mneme gives an agent durable memory without owning the agent. The host harness owns turns, tools, permissions, context injection, and model selection; Mneme owns the long-term state behind those decisions.

## 🧱 Architecture

```text
┌─────────────────────────────────────────────────────────────┐
│ Host Harness                                                │
│ Agent loop · tools · permissions · context injection        │
└──────────────────────────────┬──────────────────────────────┘
                               │ Harness Adapter
┌──────────────────────────────▼──────────────────────────────┐
│ Mneme public API                                            │
├─────────────────────────────────────────────────────────────┤
│ MnemeCore · RetrievalService · BootstrapBuilder · Usage     │
├──────────────────────┬──────────────────────┬───────────────┤
│ Domain / Lifecycle   │ Storage / Snapshot   │ Mneme AI       │
│ Evidence / Notes     │ SQLite / Markdown    │ Provider layer │
│ Retrieval / Index    │ Dreaming Scheduler   │ Streaming      │
└──────────────────────┴──────────────────────┴───────────────┘
```

Dependencies point one way:

```text
Host Harness -> Mneme Adapter -> Mneme public API

Mneme -X-> any concrete harness
```

## 🔄 Memory Lifecycle

1. The host selects a stable global, project, or thread scope id.
2. Session start builds a bounded Bootstrap from active, unexpired, verified notes.
3. The host records user requests, agent turns, and tool results as append-only evidence.
4. Queries route across memory and evidence and only return currently visible sources.
5. Exact reads use line ranges, event indexes, and content hashes.
6. Citations and retrieval/read events enter the usage ledger.
7. On session completion the host calls `seal_session()` to rebuild evidence and queue Dreaming.
8. Dreaming applies a generation-checked patch to notes, indexes, and later Bootstrap.

```mermaid
sequenceDiagram
    participant H as Host Harness
    participant M as Mneme
    participant W as Workspace
    participant D as Dreaming
    H->>M: start_session(scope_id)
    M->>W: load visible notes
    M-->>H: bounded Bootstrap
    H->>W: append evidence
    H->>M: search(query)
    M->>W: routes + visibility filters
    M-->>H: hits + citations
    H->>M: read(citation)
    M-->>H: exact source + content hash
    H->>M: seal_session()
    M->>W: rebuild evidence index
    M->>D: queue Dreaming job
    D->>W: snapshot + validate patch
    D->>W: commit notes and indexes
    D-->>M: generation update
```

## 📁 Data Layout

```text
<scope>/
├── notes/ topics/ wiki/ playbooks/ inbox/   # editable Markdown
├── MEMORY.md                                # compact navigation map
├── evidence/sessions/                       # append-only source evidence
├── archive/                                 # archived material
└── .meta/
    ├── memory.sqlite                        # metadata, lifecycle, FTS, usage
    ├── scope.lock                           # one writer per scope
    ├── revisions/<note-id>/000001.md        # note-body revisions
    └── dream-jobs/                          # Dreaming leases and jobs
```

Markdown and evidence are durable reviewable data; SQLite indexes are rebuildable derivatives. Path resolution rejects absolute paths, `..`, backslashes, and symlink escapes.

## 🔎 Retrieval Pipeline

| Route | Searches | Main use |
| --- | --- | --- |
| `memory_fts` | Markdown memory units | Path, heading, and body lexical search |
| `evidence_event_fts` | Raw evidence events | Recover complete session and tool output |
| `evidence_element_fts` | Accessibility/structured elements | Pages, controls, and atomic facts |
| `semantic_memory` | Memory vectors | Synonym and semantic recall |
| `semantic_evidence` | Evidence-event vectors | Semantic event recall |
| `semantic_element` | Element vectors | Fine-grained UI and structured recall |
| `memory_recent` | Memory units in an explicit time window | Recall by memory update time |
| `evidence_recent` | Evidence events in an explicit time window | Recall by event time |
| `memory_hierarchy` | Markdown heading parents, children, and siblings | Section-level expansion |
| `memory_graph` | Links, backlinks, and explicit supersession | Relation-based expansion |
| `evidence_hierarchy` | Parent events and atomic elements | Evidence parent and sibling expansion |

Route budgets bound candidates, and lexical, semantic, temporal, hierarchy, and graph rankings are fused with RRF; an optional reranker only touches a bounded top-N after RRF. Default filters remove inactive, expired, and changed-unverified records; optional failures produce diagnostics without blocking lexical retrieval. Each `SearchHit` retains route contributions, rerank scores, and relation provenance for explainability.

```mermaid
flowchart LR
    Q["Query"] --> R["Candidate routes<br/>FTS · semantic · temporal · hierarchy · graph"]
    R --> F["RRF fusion"]
    F --> X{"Reranker enabled?"}
    X -->|yes| RR["Bounded top-N rerank"]
    X -->|no| S["Deterministic selection"]
    RR --> S
    S --> D["Visibility + source dedupe"]
    D --> N["Optional neighbor expansion"]
    N --> P["Page + diagnostics"]
```

## 🌙 Dreaming Transactions

Dreaming has two stages:

1. Stage A reads one session's evidence and proposes a memory patch.
2. Stage B validates base generation, note revisions, evidence refs, and lifecycle.
3. The engine takes a scope lock, snapshots state, and applies creates, updates, supersessions, and deletes in one transaction.
4. Committed changes rebuild affected indexes; generation changes invalidate old Bootstrap and caches.
5. A per-scope lease prevents double workers; timeouts and crashes turn running jobs into repairs instead of replaying stale patches.

The model proposes candidates. Deterministic code owns transitions, conflict checks, and final commits.

```mermaid
sequenceDiagram
    participant A as Stage A
    participant B as Stage B
    participant S as Snapshot + Store
    participant I as Indexes
    A->>S: read session evidence
    A->>B: candidate patch
    B->>S: verify generation, refs, lifecycle
    B->>S: capture rollback snapshot
    B->>S: apply patch in one transaction under scope lock
    S->>I: rebuild affected indexes
    I-->>B: new generation
    B-->>A: applied receipt or repair
```

## 🔌 Harness Contract

- Provide a stable, reproducible `scope_id` for each memory boundary.
- Capture user request, turn, tool result, agent completion, and error evidence.
- Inject Bootstrap as low-authority background that cannot override current instructions.
- Expose search, list, read, remember, and forget tools; the host owns write/delete approval.
- Parse `<mneme-memory-citation>`, record usage, and remove the block from user-visible output.
- Call `seal_session()` when a session completes; a background worker drains Dreaming.
- Log route diagnostics, omitted notes, semantic degradation, and generation conflicts.

## 🔒 Security Boundaries

- Workspace paths stay inside one scope; symlinks, `.meta`, and evidence writes are rejected.
- Persistent text is scanned for API keys, private keys, JWTs, email addresses, and common prompt injection.
- Deletion commits lifecycle state before removing body files; old citations and caches cannot keep returning content.
- Sandboxing, permissions, and tool approval remain harness responsibilities; Mneme does not replace them.
- `MnemeCore.export()`, lifecycle audit, revisions, and Dreaming snapshots provide inspection and recovery.

## 🎯 Why Mneme

### Evidence before belief

Every editable memory note can remain connected to immutable source evidence. Memory can evolve while the source that justified it stays inspectable.

### Memory survives the harness

Mneme owns its public API, provider transport, storage format, and retrieval pipeline. A harness is a consumer, not the owner of the memory core.

### Recoverable by construction

Markdown notes, SQLite indexes, lifecycle state, revision history, tombstones, generation checks, and Dreaming snapshots make the system inspectable and recoverable rather than an opaque embedding store.

## ✨ What It Provides

- Append-only evidence for user requests, agent turns, tool results, and host-supplied observations.
- Markdown memory notes with revision, lifecycle, priority, validity, and tombstone metadata.
- Rebuildable SQLite FTS indexes plus optional semantic retrieval.
- Bounded Bootstrap context and exact line-addressed reads.
- Memory citations and retrieval/usage accounting.
- Transactional Dreaming with scheduler leases, retries, and crash recovery.
- An independent Mneme AI layer for Anthropic, Gemini, OpenAI-compatible, and OpenAI Responses.
- Deterministic release-gate evaluation and LongMemEval-V2 tooling.

## 🚀 Quick Start

Mneme requires Python 3.13 or newer.

```bash
git clone https://github.com/xyzhhh123/Mneme.git
cd Mneme
uv sync --dev
uv run pytest -q
```

Install it from another project:

```bash
uv add git+https://github.com/xyzhhh123/Mneme.git
```

Create and index a durable note:

```python
from mneme import MemoryIndex, MemoryScope, MemoryStore, ScopeWorkspace

workspace = ScopeWorkspace(".mneme/project")
store = MemoryStore(workspace, MemoryScope.PROJECT, "project")

store.create_note(
    "notes/package-manager.md",
    "# Package Manager\n\nUse pnpm in this repository.",
    note_id="package-manager",
)

MemoryIndex(workspace).rebuild(store)
```

## 🐍 Python API

Primary public entry points:

- `ScopeWorkspace` and `scope_directory()`
- `MemoryStore`
- `MemoryIndex` and `EvidenceIndex`
- `RetrievalService`
- `BootstrapBuilder`
- `UsageStore`
- `DreamingEngine`, `DreamingService`, and `DreamingScheduler`
- `MnemeCore`
- `mneme.ai.create_provider()`

A host can compose the lower-level services or use the `MnemeCore` facade.

## 🧩 Memory Model

| Layer | Purpose | Authority |
| --- | --- | --- |
| Evidence | Immutable session, tool, and imported observations | Primary source |
| Notes | Markdown memory with revisions and lifecycle state | Interpreted memory |
| Indexes | FTS and optional semantic retrieval representations | Rebuildable derivative |
| Bootstrap | Budgeted memory map injected into the host context | Bounded projection |
| Dreaming | Transactional consolidation from evidence into notes | Audited mutation |

Lifecycle states include `active`, `stale`, `superseded`, `archived`, and `deleted`. Hard deletion increments generation so old projections and search results become invalid.

## 🧪 Evaluation

Run the deterministic release gate:

```bash
uv run pytest -q mneme/tests/test_evaluation.py
```

Inspect the structured report directly:

```python
from mneme.evaluation import MemoryEvaluator

report = MemoryEvaluator().run()
print(report.as_dict())
```

The gate covers active-note retrieval, stale/deleted exclusion, scope isolation, evidence search, and Bootstrap usage priority.

LongMemEval-V2 adapters, route analysis, parallel execution, and release manifests live under [`bench/`](../../bench/README.md). They run against an external benchmark checkout and do not enter the memory core.

The initial standalone snapshot reports:

```text
173 passed, 1 skipped
```

## ⚠️ Current Limits

- Retrieval is lexical-first; semantic recall depends on an embedding provider.
- Each scope uses one SQLite database and is optimized for a single writer.
- Dreaming's automatic trigger and multi-note scope consolidation are incomplete.
- `MEMORY.md` is a maintained representation but not yet part of every host Bootstrap.
- Safety scanning is rule-based, not a complete policy engine.
- Indexing and query performance at very large scopes still need systematic benchmarks.

## 📚 Documentation

| Document | Contents |
| --- | --- |
| [Design](../design.md) | Architecture, lifecycle, retrieval, Dreaming, and constraints |
| [Benchmark guide](../../bench/README.md) | LongMemEval-V2 adapters and analysis tools |
| [InsightMem notes](../insightmem.md) | Related memory-system research |
| [Resurface notes](../resurface.md) | Retrieval-service research |
| [Research index](../research/README.md) | Benchmark evidence and design audits |

## 🤝 Contributing

Keep memory-domain logic inside `mneme/`, harness behavior inside adapters, and benchmark control flow inside `bench/`. Changes to those contracts should include lifecycle, persistence, retrieval, and recovery tests.

## ⚖️ License

MIT

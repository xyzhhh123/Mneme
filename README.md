<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/banner-dark.svg">
  <img src="docs/banner-light.svg" alt="Mneme" width="700">
</picture>

[![CI](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml/badge.svg)](https://github.com/xyzhhh123/Mneme/actions/workflows/ci.yml)
![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776ab?style=flat-square)
![License MIT](https://img.shields.io/badge/license-MIT-3da639?style=flat-square)
![Status alpha](https://img.shields.io/badge/status-alpha-f0a24a?style=flat-square)

**Evidence-led long-term memory for AI agents.**

Mneme gives an agent durable memory without owning the agent. It stores raw
evidence, maintains auditable memory notes, rebuilds search indexes, retrieves
exact sources, and consolidates experience with transactional Dreaming.

[Why Mneme](#why-mneme) · [Quick start](#quick-start) · [Architecture](#architecture) · [Python API](#python-api) · [Evaluation](#evaluation) · [Documentation](#documentation)

</div>

Mneme is a memory runtime, not a chat shell or agent loop. The host harness
owns turns, tools, context injection, permissions, and model selection. Mneme
owns the durable memory state behind those decisions.

## Why Mneme

### Evidence before belief

Every useful claim can remain connected to immutable source evidence. Memory
can be revised independently of the evidence that justified it.

### Memory survives the harness

Mneme has its own public API, provider transport, storage format, and retrieval
pipeline. Gradus is one consumer, not the owner. Replacing the host harness
does not require migrating the memory core.

### Recoverable by construction

Markdown notes, SQLite indexes, lifecycle metadata, revision history,
tombstones, generation checks, and Dreaming snapshots make the system
inspectable and recoverable rather than an opaque embedding bucket.

## What It Provides

- Append-only evidence for user requests, agent turns, tool results, and
  host-supplied observations.
- Markdown memory notes with revision, lifecycle, priority, validity, and
  tombstone metadata.
- Rebuildable SQLite FTS indexes with optional semantic retrieval.
- Bounded bootstrap context and exact line-addressed reads.
- Memory citations and retrieval/usage accounting.
- Transactional Dreaming with scheduler leases, retries, and crash recovery.
- A harness-neutral AI layer for Anthropic, Gemini, OpenAI-compatible, and
  OpenAI Responses endpoints.
- Deterministic release-gate evaluation and LongMemEval-V2 tooling.

## Quick Start

Mneme requires Python 3.13 or newer.

```bash
git clone https://github.com/xyzhhh123/Mneme.git
cd Mneme
uv sync --dev
uv run pytest -q
```

Use Mneme from another project:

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

Search memory and return exact excerpts:

```python
from mneme import (
    EvidenceIndex,
    RetrievalService,
    SearchDomain,
    SearchRequest,
)

evidence = EvidenceIndex(workspace)
evidence.rebuild()
retrieval = RetrievalService(store, MemoryIndex(workspace), evidence)

results = retrieval.search(
    SearchRequest(
        query="pnpm",
        domain=SearchDomain.MEMORY,
        limit=5,
        excerpt_chars=400,
    )
)

for hit in results.hits:
    print(hit.note_id, hit.line_start, hit.excerpt)
```

Indexes are derivatives. Durable notes and evidence remain authoritative and
can be reindexed after external edits or upgrades.

## Architecture

```text
┌─────────────────────────────────────────────────────────────┐
│ Host harness                                                │
│ agent loop · tools · permissions · context injection        │
└──────────────────────────────┬──────────────────────────────┘
                               │ harness adapter
┌──────────────────────────────▼──────────────────────────────┐
│ Mneme public API                                            │
├─────────────────────────────────────────────────────────────┤
│ MnemeCore · RetrievalService · BootstrapBuilder · Usage     │
├──────────────────────┬──────────────────────┬───────────────┤
│ Domain & lifecycle   │ Storage & snapshots  │ Mneme AI       │
│ Evidence & notes     │ SQLite / Markdown    │ provider layer │
│ Retrieval & indexes  │ Dreaming scheduler   │ streaming      │
└──────────────────────┴──────────────────────┴───────────────┘
```

Dependency direction is one-way:

```text
host harness -> Mneme adapter -> Mneme public API

Mneme -X-> Gradus or any other product harness
```

### Harness responsibilities

- Capture session and tool events.
- Decide what context enters the model request.
- Expose memory tools and permission controls.
- Enforce sandbox, approval, and lifecycle policy.
- Own benchmark-specific control flow.

### Mneme responsibilities

- Scope isolation and durable memory state.
- Evidence, notes, indexes, lifecycle, and citations.
- Retrieval and bounded context assembly.
- Dreaming transactions and scheduler recovery.
- Provider transport for memory-owned model operations.

## Memory Model

| Layer | Purpose | Authority |
| --- | --- | --- |
| Evidence | Immutable observations from sessions, tools, and imports | Primary source |
| Notes | Curated Markdown memory with revisions and lifecycle state | Interpreted memory |
| Indexes | FTS and optional semantic retrieval representations | Rebuildable derivative |
| Bootstrap | Budgeted memory map for the host context | Bounded projection |
| Dreaming | Transactional consolidation from evidence into notes | Audited mutation |

Lifecycle states include `active`, `stale`, `superseded`, `archived`, and
`deleted`. Hard deletion increments generation state so stale projections and
search results can be invalidated.

## Python API

The main public entry points are:

- `ScopeWorkspace` and `scope_directory()`
- `MemoryStore`
- `MemoryIndex` and `EvidenceIndex`
- `RetrievalService`
- `BootstrapBuilder`
- `UsageStore`
- `DreamingEngine`, `DreamingService`, and `DreamingScheduler`
- `MnemeCore`
- `mneme.ai.create_provider()`

`MnemeCore` is the convenience facade when a host needs several services
together. Lower-level callers can compose only what they need.

## Evaluation

Run the deterministic release gate:

```bash
uv run pytest -q mneme/tests/test_evaluation.py
```

Or inspect its structured report:

```python
from mneme.evaluation import MemoryEvaluator

report = MemoryEvaluator().run()
print(report.as_dict())
```

The gate covers active-note retrieval, stale and deleted exclusion, scope
isolation, evidence search, and bootstrap usage priority.

LongMemEval-V2 adapters, route analysis, parallel execution, and release
manifests live under [`bench/`](bench/README.md). They operate against an
external benchmark checkout and remain separate from the memory core.

The initial standalone test suite reports:

```text
173 passed, 1 skipped
```

## Gradus Integration

Mneme was extracted from Gradus after the memory core became harness-neutral.
The dependency is:

```text
Gradus -> Mneme
```

Gradus owns the adapter: session evidence capture, memory tools, context
injection, Web UI, permissions, and approvals. Mneme owns storage, retrieval,
lifecycle, citations, and Dreaming.

## Current Limits

- Retrieval is lexical-first; semantic recall depends on an embedding provider.
- Each scope uses one SQLite database and is optimized for a single writer.
- Dreaming's automatic trigger and multi-note scope consolidation are not
  complete.
- `MEMORY.md` is a maintained workspace representation but is not yet part of
  every host bootstrap.
- Safety scanning is rule-based, not a complete policy engine.
- Performance at very large scopes still needs systematic benchmarking.

## Documentation

| Document | Contents |
| --- | --- |
| [Design](docs/design.md) | Architecture, lifecycle, retrieval, Dreaming, and constraints |
| [Benchmark guide](bench/README.md) | LongMemEval-V2 adapters and analysis tools |
| [InsightMem notes](docs/insightmem.md) | Related memory-system research |
| [Resurface notes](docs/resurface.md) | Retrieval-service research |
| [Research index](docs/research/README.md) | Benchmark evidence and design audits |

## Contributing

Keep memory-domain logic inside `mneme/`, harness behavior inside adapters,
and benchmark control flow inside `bench/`. Add tests for lifecycle,
persistence, retrieval, and failure recovery when changing those contracts.

## License

MIT

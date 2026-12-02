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

## Architecture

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

Mneme -X-> Gradus or any concrete harness
```

## Why Mneme

### Evidence before belief

Every editable memory note can remain connected to immutable source evidence. Memory can evolve while the source that justified it stays inspectable.

### Memory survives the harness

Mneme owns its public API, provider transport, storage format, and retrieval pipeline. Gradus is one consumer, not the owner of the memory core.

### Recoverable by construction

Markdown notes, SQLite indexes, lifecycle state, revision history, tombstones, generation checks, and Dreaming snapshots make the system inspectable and recoverable rather than an opaque embedding store.

## What It Provides

- Append-only evidence for user requests, agent turns, tool results, and host-supplied observations.
- Markdown memory notes with revision, lifecycle, priority, validity, and tombstone metadata.
- Rebuildable SQLite FTS indexes plus optional semantic retrieval.
- Bounded Bootstrap context and exact line-addressed reads.
- Memory citations and retrieval/usage accounting.
- Transactional Dreaming with scheduler leases, retries, and crash recovery.
- An independent Mneme AI layer for Anthropic, Gemini, OpenAI-compatible, and OpenAI Responses.
- Deterministic release-gate evaluation and LongMemEval-V2 tooling.

## Quick Start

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

## Python API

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

## Memory Model

| Layer | Purpose | Authority |
| --- | --- | --- |
| Evidence | Immutable session, tool, and imported observations | Primary source |
| Notes | Markdown memory with revisions and lifecycle state | Interpreted memory |
| Indexes | FTS and optional semantic retrieval representations | Rebuildable derivative |
| Bootstrap | Budgeted memory map injected into the host context | Bounded projection |
| Dreaming | Transactional consolidation from evidence into notes | Audited mutation |

Lifecycle states include `active`, `stale`, `superseded`, `archived`, and `deleted`. Hard deletion increments generation so old projections and search results become invalid.

## Evaluation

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

## Gradus Integration

Mneme was extracted from Gradus while remaining harness-neutral. The dependency is:

```text
Gradus -> Mneme
```

Gradus owns the adapter: session evidence capture, memory tools, context injection, Web UI, permissions, and approvals. Mneme owns storage, retrieval, lifecycle, citations, and Dreaming.

## Current Limits

- Retrieval is lexical-first; semantic recall depends on an embedding provider.
- Each scope uses one SQLite database and is optimized for a single writer.
- Dreaming's automatic trigger and multi-note scope consolidation are incomplete.
- `MEMORY.md` is a maintained representation but not yet part of every host Bootstrap.
- Safety scanning is rule-based, not a complete policy engine.
- Indexing and query performance at very large scopes still need systematic benchmarks.

## Documentation

| Document | Contents |
| --- | --- |
| [Design](../design.md) | Architecture, lifecycle, retrieval, Dreaming, and constraints |
| [Benchmark guide](../../bench/README.md) | LongMemEval-V2 adapters and analysis tools |
| [InsightMem notes](../insightmem.md) | Related memory-system research |
| [Resurface notes](../resurface.md) | Retrieval-service research |
| [Research index](../research/README.md) | Benchmark evidence and design audits |

## Contributing

Keep memory-domain logic inside `mneme/`, harness behavior inside adapters, and benchmark control flow inside `bench/`. Changes to those contracts should include lifecycle, persistence, retrieval, and recovery tests.

## License

MIT

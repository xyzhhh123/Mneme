# Mneme

**Harness-neutral long-term memory for AI agents.**

Mneme stores what an agent should remember across sessions, then finds it
again with evidence. It is a memory runtime, not an agent loop: host harnesses
capture events, expose tools, inject context, and enforce permissions.

## What It Provides

- append-only evidence records for user requests, turns, tool results, and
  externally supplied observations;
- Markdown memory notes with revision, lifecycle, priority, validity, and
  tombstone metadata;
- rebuildable SQLite FTS indexes plus optional semantic retrieval;
- bounded bootstrap context and exact source reads;
- usage and citation accounting;
- transactional Dreaming with scheduler leases and crash recovery;
- a harness-neutral AI layer with Anthropic, Gemini, OpenAI-compatible, and
  OpenAI Responses providers;
- deterministic evaluation cases and LongMemEval-V2 integration tooling.

## Install

Mneme requires Python 3.13 or newer.

```bash
git clone https://github.com/xyzhhh123/Mneme.git
cd Mneme
uv sync --dev
uv run pytest -q
```

To use it as a dependency:

```bash
uv add git+https://github.com/xyzhhh123/Mneme.git
```

## Basic Use

```python
from mneme import MemoryScope, MemoryStore, ScopeWorkspace

workspace = ScopeWorkspace(".mneme/project")
store = MemoryStore(workspace, MemoryScope.PROJECT, "project")

store.create_note(
    "notes/package-manager.md",
    "# Package Manager\n\nUse pnpm in this repository.",
    note_id="package-manager",
)
```

Indexes are derivatives of durable data. Rebuild them after external edits:

```python
from mneme import MemoryIndex

MemoryIndex(workspace).rebuild(store)
```

A host can additionally use `RetrievalService`, `BootstrapBuilder`,
`UsageStore`, `DreamingScheduler`, and `MnemeCore`. See the tests for complete
examples.

## Architecture

```text
host harness
  -> harness adapter
  -> mneme public API
       -> domain / storage / indexes / retrieval
       -> bootstrap / usage / Dreaming
       -> mneme.ai providers
```

The dependency direction is one-way. Active code under `mneme/` must not
import Gradus or any other product harness.

The harness owns:

- the main agent loop and model configuration;
- event capture and session lifecycle;
- tool registration, context injection, and permission decisions;
- benchmark-specific control flow.

Mneme owns:

- scope isolation and durable memory state;
- evidence, notes, indexes, lifecycle, and citations;
- retrieval and bounded context assembly;
- Dreaming transactions and scheduler recovery;
- provider transport used by memory-owned model operations.

## Evaluation

The deterministic release gate lives in `mneme/evaluation`:

```bash
uv run pytest -q mneme/tests/test_evaluation.py
```

LongMemEval-V2 and route-analysis tooling lives under [`bench/`](bench/README.md).
Those scripts operate against an external benchmark checkout and do not make
benchmark control flow part of the memory core.

## Relationship To Gradus

Mneme was extracted from the Gradus repository after the memory core was made
harness-neutral. Gradus consumes Mneme; Mneme does not depend on Gradus.

## Documentation

- [Design](docs/design.md)
- [InsightMem notes](docs/insightmem.md)
- [Resurface notes](docs/resurface.md)
- [Benchmark research](docs/research/README.md)

## License

MIT

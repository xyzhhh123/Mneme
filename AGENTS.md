# AGENTS.md

## Layout

```text
mneme/          memory core, storage, retrieval, Dreaming, and owned AI layer
bench/          LongMemEval-V2 adapters, runners, analyzers, and offline tests
docs/           design notes and benchmark research
```

## Boundaries

- Active code under `mneme/` must never import Gradus or another product
  harness.
- Harness-specific event capture, tools, context injection, and permission
  decisions belong to consumers.
- Benchmark-specific control flow belongs in `bench/`, not in the core.
- `mneme/ai/` owns provider transport used by Dreaming and semantic retrieval.

## Commands

```bash
uv sync --dev
uv run pytest -q
uv run python scripts/check_readmes.py
uv run pytest -q mneme/tests/test_evaluation.py
```

Benchmark commands require an external LongMemEval-V2 checkout and model
credentials. Keep generated run artifacts out of Git.

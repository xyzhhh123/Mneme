# Mneme Benchmark Tooling

This directory integrates Mneme with LongMemEval-V2 without moving benchmark
control flow into the memory core.

## Main Entry Points

- `lme_memory_mneme.py`: Mneme implementation of the benchmark `Memory` API.
- `lme_query_agent.py`: bounded search/read/submit evidence controller.
- `run_lme_harness.py`: transport wrapper around an unmodified LongMemEval-V2
  checkout.
- `run_lme_parallel.py`: resumable parallel runner and memory-cache manager.
- `analyze_lme_results.py`: paired answer-quality comparison.
- `analyze_lme_routes.py`: replay saved searches by retrieval route.
- `diagnose_lme_evidence.py`: offline evidence and assembly diagnostics.
- `prepare_lme_slice.py`: deterministic benchmark slice construction.
- `release_manifest.py`: hashes, runtime-source scan, and leakage checks.

## Benchmark Model

The memory-owned provider is configured independently:

```bash
export MNEME_DREAM_API_KEY=...
export MNEME_DREAM_BASE_URL=https://example.invalid/v1
export MNEME_DREAM_MODEL=...
```

LongMemEval-V2 itself and its Python dependencies are external. Mneme does not
vendor the benchmark repository or its datasets.

## Example

```bash
uv run python bench/run_lme_harness.py \
  --repo /path/to/LongMemEval-V2 \
  --output-dir /path/to/result \
  --model your-reader-model
```

Use `--help` on the individual scripts for required paths, cache settings,
route filtering, and output options.

Generated runs, caches, datasets, and traces must stay outside Git.

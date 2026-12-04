"""Deterministic retrieval benchmark metrics collection."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
import math
import time

from ..index.semantic import SemanticIndex
from ..retrieval.types import SearchResults


@dataclass(frozen=True, slots=True)
class RetrievalBenchmarkManifest:
    dataset: str
    k: int
    provider_identity: str
    concurrency: int
    environment: str
    mneme_version: str

    def as_dict(self) -> dict[str, object]:
        return asdict(self)

    @classmethod
    def from_mapping(
        cls,
        value: dict[str, object],
    ) -> RetrievalBenchmarkManifest:
        required = {
            "dataset": str,
            "k": int,
            "provider_identity": str,
            "concurrency": int,
            "environment": str,
            "mneme_version": str,
        }
        missing = [key for key in required if key not in value]
        if missing:
            raise ValueError(
                "benchmark manifest missing: " + ", ".join(sorted(missing))
            )
        normalized: dict[str, object] = {}
        for key, expected in required.items():
            item = value[key]
            if expected is int:
                if isinstance(item, bool) or not isinstance(item, int) or item < 1:
                    raise ValueError(f"benchmark manifest {key} must be positive")
            elif not isinstance(item, expected) or not str(item).strip():
                raise ValueError(
                    f"benchmark manifest {key} must be a non-empty string"
                )
            normalized[key] = item
        return cls(**normalized)


@dataclass(frozen=True, slots=True)
class RetrievalBenchmarkReport:
    iterations: int
    result_count: int
    result_tokens_estimated: int
    recall_at_k: float | None
    duplicate_rate: float
    page_overlap_rate: float
    busy_routes: int
    degraded_routes: int
    query_embedding_ms: float
    backfill_attempts: int
    backfill_succeeded: int
    kept_index_build_latency_ms: float | None
    p50_latency_ms: float
    p95_latency_ms: float
    semantic_space: dict[str, object]
    process_space_pool: dict[str, object]
    manifest: dict[str, object]

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def benchmark_retrievals(
    operation: Callable[[], SearchResults],
    *,
    iterations: int = 20,
    semantic_index: SemanticIndex | None = None,
    expected_source_ids: tuple[tuple[str, ...], ...] = (),
    page_sequences: tuple[tuple[str, ...], ...] = (),
    manifest: RetrievalBenchmarkManifest | dict[str, object] | None = None,
) -> RetrievalBenchmarkReport:
    if iterations < 1:
        raise ValueError("iterations must be positive")
    if manifest is None:
        raise ValueError("benchmark manifest is required")
    manifest_value = (
        manifest
        if isinstance(manifest, RetrievalBenchmarkManifest)
        else RetrievalBenchmarkManifest.from_mapping(manifest)
    )
    latencies: list[float] = []
    result_count = 0
    busy_routes = 0
    degraded_routes = 0
    query_embedding_ms = 0.0
    backfill_attempts = 0
    backfill_succeeded = 0
    result_tokens = 0
    result_duplicate_rates: list[float] = []
    recall_hits = 0
    recall_expected = 0
    for iteration in range(iterations):
        started = time.perf_counter()
        results = operation()
        latencies.append((time.perf_counter() - started) * 1000)
        result_count += len(results.hits)
        source_ids = tuple(hit.source_id for hit in results.hits)
        result_duplicate_rates.append(
            0.0
            if not source_ids
            else 1.0 - len(set(source_ids)) / len(source_ids)
        )
        result_tokens += sum(
            max(1, len(hit.excerpt) // 4) for hit in results.hits
        )
        for diagnostic in results.route_diagnostics:
            if diagnostic.status == "busy":
                busy_routes += 1
            elif diagnostic.status in {"unavailable", "timeout"}:
                degraded_routes += 1
            query_embedding_ms += diagnostic.query_embedding_ms or 0.0
            backfill_attempts += diagnostic.backfill_attempted
            backfill_succeeded += diagnostic.backfill_succeeded
        if iteration < len(expected_source_ids):
            expected = set(expected_source_ids[iteration])
            actual = {hit.source_id for hit in results.hits}
            recall_hits += len(expected & actual)
            recall_expected += len(expected)
    ordered = sorted(latencies)
    duplicate_rate = (
        sum(result_duplicate_rates) / len(result_duplicate_rates)
        if result_duplicate_rates
        else 0.0
    )
    overlaps: list[float] = []
    for left, right in zip(page_sequences, page_sequences[1:]):
        denominator = max(1, min(len(left), len(right)))
        overlaps.append(len(set(left) & set(right)) / denominator)
    semantic_space = (
        semantic_index.space_status() if semantic_index is not None else {}
    )
    return RetrievalBenchmarkReport(
        iterations=iterations,
        result_count=result_count,
        result_tokens_estimated=result_tokens,
        recall_at_k=(
            recall_hits / recall_expected if recall_expected else None
        ),
        duplicate_rate=duplicate_rate,
        page_overlap_rate=(sum(overlaps) / len(overlaps) if overlaps else 0.0),
        busy_routes=busy_routes,
        degraded_routes=degraded_routes,
        query_embedding_ms=query_embedding_ms,
        backfill_attempts=backfill_attempts,
        backfill_succeeded=backfill_succeeded,
        kept_index_build_latency_ms=(
            semantic_space.get("build_latency_ms")
            if semantic_space
            else None
        ),
        p50_latency_ms=_percentile(ordered, 0.50),
        p95_latency_ms=_percentile(ordered, 0.95),
        semantic_space=semantic_space,
        process_space_pool=(
            semantic_index.space_registry.status()
            if semantic_index is not None
            else {}
        ),
        manifest=manifest_value.as_dict(),
    )


def _percentile(ordered: list[float], ratio: float) -> float:
    index = max(0, math.ceil(len(ordered) * ratio) - 1)
    return ordered[index]

"""Deterministic retrieval benchmark metrics collection."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
import math
import time

from ..index.semantic import SemanticIndex
from ..retrieval.types import SearchResults


@dataclass(frozen=True, slots=True)
class RetrievalBenchmarkReport:
    iterations: int
    result_count: int
    busy_routes: int
    degraded_routes: int
    p50_latency_ms: float
    p95_latency_ms: float
    semantic_space: dict[str, object]
    process_space_pool: dict[str, object]

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def benchmark_retrievals(
    operation: Callable[[], SearchResults],
    *,
    iterations: int = 20,
    semantic_index: SemanticIndex | None = None,
) -> RetrievalBenchmarkReport:
    if iterations < 1:
        raise ValueError("iterations must be positive")
    latencies: list[float] = []
    result_count = 0
    busy_routes = 0
    degraded_routes = 0
    for _ in range(iterations):
        started = time.perf_counter()
        results = operation()
        latencies.append((time.perf_counter() - started) * 1000)
        result_count += len(results.hits)
        for diagnostic in results.route_diagnostics:
            if diagnostic.status == "busy":
                busy_routes += 1
            elif diagnostic.status in {"unavailable", "timeout"}:
                degraded_routes += 1
    ordered = sorted(latencies)
    return RetrievalBenchmarkReport(
        iterations=iterations,
        result_count=result_count,
        busy_routes=busy_routes,
        degraded_routes=degraded_routes,
        p50_latency_ms=_percentile(ordered, 0.50),
        p95_latency_ms=_percentile(ordered, 0.95),
        semantic_space=(
            semantic_index.space_status() if semantic_index is not None else {}
        ),
        process_space_pool=(
            semantic_index.space_registry.status()
            if semantic_index is not None
            else {}
        ),
    )


def _percentile(ordered: list[float], ratio: float) -> float:
    index = max(0, math.ceil(len(ordered) * ratio) - 1)
    return ordered[index]

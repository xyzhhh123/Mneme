from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import pytest

from mneme import (
    EvidenceIndex,
    MemoryIndex,
    MemoryScope,
    MemoryStore,
    RetrievalPolicy,
    RetrievalService,
    ScopeWorkspace,
    SearchDomain,
    SearchRequest,
    SemanticIndex,
)
from mneme.ai.embeddings import EmbeddingUnavailable
from mneme.diagnostics import benchmark_retrievals

NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)


class GateEmbedder:
    identity = "gate:2"
    dimensions = 2

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    def embed(self, texts, *, timeout_seconds=None):
        del timeout_seconds
        self.calls += 1
        if self.fail:
            raise EmbeddingUnavailable("gate provider unavailable")
        return tuple(
            (1.0, 0.0) if "meaning" in text or "hidden" in text else (0.0, 1.0)
            for text in texts
        )


def make_service(
    path: Path,
    *,
    fail: bool = False,
    policy: RetrievalPolicy | None = None,
    max_concurrency: int = 4,
):
    store = MemoryStore(
        ScopeWorkspace(path),
        MemoryScope.PROJECT,
        "project",
    )
    index = MemoryIndex(store.workspace)
    evidence = EvidenceIndex(store.workspace)
    provider = GateEmbedder(fail=fail)
    semantic = SemanticIndex(
        workspace=store.workspace,
        store=store,
        memory_index=index,
        evidence_index=evidence,
        provider=provider,
        prebuild_on_write=False,
        max_concurrency=max_concurrency,
    )
    service = RetrievalService(
        store,
        index,
        evidence,
        semantic_index=semantic,
        policy=policy,
    )
    return store, index, service, provider


def request(query: str) -> SearchRequest:
    return SearchRequest(
        query=query,
        domain=SearchDomain.MEMORY,
        limit=5,
        excerpt_chars=120,
    )


def test_semantic_gate_proves_route_is_really_called(tmp_path: Path) -> None:
    store, index, service, provider = make_service(tmp_path / "project")
    store.create_note(
        "notes/hidden.md",
        "# Hidden\n\nhidden concept",
        note_id="hidden",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(request("meaning"))

    assert [hit.note_id for hit in results.hits] == ["hidden"]
    assert provider.calls > 0


def test_semantic_gate_provider_failure_keeps_lexical(
    tmp_path: Path,
) -> None:
    store, index, service, _ = make_service(
        tmp_path / "project",
        fail=True,
    )
    store.create_note(
        "notes/needle.md",
        "# Needle\n\nneedle exact value",
        note_id="needle",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(request("needle"))

    assert [hit.note_id for hit in results.hits] == ["needle"]


def test_semantic_gate_serial_and_concurrent_results_match(
    tmp_path: Path,
) -> None:
    store, index, service, _ = make_service(tmp_path / "project")
    store.create_note(
        "notes/hidden.md",
        "# Hidden\n\nhidden concept",
        note_id="hidden",
        now=NOW,
    )
    index.rebuild(store)

    serial = service.search(request("meaning"))
    with ThreadPoolExecutor(max_workers=4) as executor:
        concurrent = tuple(
            executor.map(
                lambda _: service.search(request("meaning")),
                range(4),
            )
        )

    expected = [hit.note_id for hit in serial.hits]
    assert all(
        [hit.note_id for hit in result.hits] == expected
        for result in concurrent
    )


def test_gate_lexical_only_does_not_call_provider(tmp_path: Path) -> None:
    store, index, service, provider = make_service(
        tmp_path / "project",
        policy=RetrievalPolicy(enabled_routes=("memory_fts",)),
    )
    store.create_note(
        "notes/needle.md",
        "# Needle\n\nneedle exact value",
        note_id="needle",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(request("needle"))

    assert [hit.note_id for hit in results.hits] == ["needle"]
    assert provider.calls == 0


def test_gate_heavy_busy_is_diagnostic_and_lexical_survives(
    tmp_path: Path,
) -> None:
    store, index, service, _ = make_service(
        tmp_path / "project",
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "semantic_memory"),
            semantic_query_timeout_seconds=0.01,
        ),
        max_concurrency=1,
    )
    store.create_note(
        "notes/needle.md",
        "# Needle\n\nneedle exact value",
        note_id="needle",
        now=NOW,
    )
    index.rebuild(store)
    assert service.semantic_index is not None
    assert service.semantic_index._heavy_gate.acquire(timeout=1)
    try:
        results = service.search(request("needle"))
    finally:
        service.semantic_index._heavy_gate.release()

    assert [hit.note_id for hit in results.hits] == ["needle"]
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "semantic_memory"
    )
    assert diagnostic.status == "busy"
    assert diagnostic.retryable


def test_gate_reports_runtime_metrics(tmp_path: Path) -> None:
    store, index, service, _ = make_service(tmp_path / "project")
    store.create_note(
        "notes/hidden.md",
        "# Hidden\n\nhidden concept",
        note_id="hidden",
        now=NOW,
    )
    index.rebuild(store)
    expected_source_id = service.search(request("meaning")).hits[0].source_id

    report = benchmark_retrievals(
        lambda: service.search(request("meaning")),
        iterations=3,
        semantic_index=service.semantic_index,
        expected_source_ids=tuple(
            (expected_source_id,) for _ in range(3)
        ),
        page_sequences=(
            (expected_source_id,),
            (expected_source_id,),
        ),
        manifest={
            "dataset": "gate-fixture",
            "k": 5,
            "provider_identity": "gate:2",
            "concurrency": 1,
            "environment": "test",
            "mneme_version": "0.1.0",
        },
    )

    assert report.iterations == 3
    assert report.result_count == 3
    assert report.recall_at_k == 1.0
    assert report.duplicate_rate == 0.0
    assert report.page_overlap_rate == 1.0
    assert report.result_tokens_estimated > 0
    assert report.kept_index_build_latency_ms is not None
    assert report.manifest["dataset"] == "gate-fixture"
    assert report.p95_latency_ms >= report.p50_latency_ms >= 0
    assert report.process_space_pool["spaces"] >= 1


def test_gate_requires_complete_benchmark_manifest(tmp_path: Path) -> None:
    store, index, service, _ = make_service(tmp_path / "project")
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)

    with pytest.raises(ValueError, match="manifest missing"):
        benchmark_retrievals(
            lambda: service.search(request("meaning")),
            iterations=1,
            semantic_index=service.semantic_index,
            manifest={
                "dataset": "gate-fixture",
                "k": 5,
            },
        )

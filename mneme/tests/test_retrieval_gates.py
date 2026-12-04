from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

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


def make_service(path: Path, *, fail: bool = False):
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
    )
    service = RetrievalService(
        store,
        index,
        evidence,
        semantic_index=semantic,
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

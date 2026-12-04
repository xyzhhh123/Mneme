from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import time

import pytest

from mneme import (
    EvidenceIndex,
    InvalidRecordError,
    MemoryIndex,
    MemoryScope,
    MemoryStore,
    RetrievalPolicy,
    RetrievalService,
    RelationContribution,
    RetrievalIntegrityError,
    ScopeWorkspace,
    SearchDomain,
    SearchRequest,
    SemanticIndex,
    SemanticBusy,
)
from mneme.ai.embeddings import EmbeddingUnavailable
from mneme.retrieval.rerank import RerankOutcome

NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


class FixedReranker:
    def __init__(self, scores: tuple[float | None, ...]) -> None:
        self.scores = scores
        self.calls = 0

    def rerank(self, query, candidates, *, deadline, max_backfill):
        del query, deadline, max_backfill
        self.calls += 1
        return RerankOutcome(self.scores[: len(candidates)])


class FailingReranker:
    def rerank(self, query, candidates, *, deadline, max_backfill):
        del query, candidates, deadline, max_backfill
        raise EmbeddingUnavailable("rerank provider unavailable")


class TimeoutReranker:
    def rerank(self, query, candidates, *, deadline, max_backfill):
        del query, candidates, deadline, max_backfill
        raise EmbeddingUnavailable("rerank deadline exceeded")


class WrongScoreCountReranker:
    def rerank(self, query, candidates, *, deadline, max_backfill):
        del query, candidates, deadline, max_backfill
        return RerankOutcome((1.0,))


class ConceptEmbedder:
    identity = "concept:2"
    dimensions = 2

    def embed(self, texts, *, timeout_seconds=None):
        del timeout_seconds
        return tuple(
            (1.0, 0.0)
            if text.casefold() == "shared" or "target" in text.casefold()
            else (0.0, 1.0)
            for text in texts
        )


def make_service(
    home: Path,
    *,
    policy: RetrievalPolicy | None = None,
    reranker=None,
    semantic: bool = False,
    clock=None,
    cursor_snapshot_ttl_seconds: float = 300.0,
    cursor_snapshot_limit: int = 128,
    cursor_snapshot_bytes_limit: int = 8 * 1024 * 1024,
) -> tuple[MemoryStore, MemoryIndex, EvidenceIndex, RetrievalService]:
    store = MemoryStore(
        ScopeWorkspace(home / "project"),
        MemoryScope.PROJECT,
        "project",
    )
    index = MemoryIndex(store.workspace)
    evidence = EvidenceIndex(store.workspace)
    semantic_index = (
        SemanticIndex(
            workspace=store.workspace,
            store=store,
            memory_index=index,
            evidence_index=evidence,
            provider=ConceptEmbedder(),
            prebuild_on_write=False,
        )
        if semantic
        else None
    )
    service = RetrievalService(
        store,
        index,
        evidence,
        semantic_index=semantic_index,
        policy=policy or RetrievalPolicy(),
        clock=clock,
        reranker=reranker,
        cursor_snapshot_ttl_seconds=cursor_snapshot_ttl_seconds,
        cursor_snapshot_limit=cursor_snapshot_limit,
        cursor_snapshot_bytes_limit=cursor_snapshot_bytes_limit,
    )
    return store, index, evidence, service


def search(
    query: str,
    *,
    domain: SearchDomain = SearchDomain.MEMORY,
    after: datetime | None = None,
    before: datetime | None = None,
    path_prefix: str | None = None,
    limit: int = 5,
    cursor: int = 0,
) -> SearchRequest:
    return SearchRequest(
        query=query,
        domain=domain,
        limit=limit,
        excerpt_chars=120,
        cursor=cursor,
        path_prefix=path_prefix,
        after=after,
        before=before,
    )


def add_shared_notes(store: MemoryStore, index: MemoryIndex) -> None:
    for name in ("a", "b", "c"):
        store.create_note(
            f"notes/{name}.md",
            f"# {name}\n\nshared {name}",
            note_id=name,
            now=NOW,
        )
    index.rebuild(store)


def test_post_rrf_reranker_can_reorder_fused_hits(tmp_path: Path) -> None:
    reranker = FixedReranker((-1.0, 1.0, 0.0))
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
            rerank_enabled=True,
            rerank_top_n=2,
            rerank_weight=1.0,
            rerank_timeout_seconds=5.0,
        ),
        reranker=reranker,
    )
    add_shared_notes(store, index)

    results = service.search(search("shared"))

    assert [hit.note_id for hit in results.hits[:2]] == ["b", "a"]
    assert results.hits[0].rerank_applied
    assert results.hits[0].rrf_score is not None
    assert results.hits[0].rerank_score == 1.0
    diagnostic = next(
        item for item in results.route_diagnostics if item.route == "rerank"
    )
    assert diagnostic.status == "ok"
    assert diagnostic.latency_ms is not None
    assert diagnostic.candidate_count == 2
    assert diagnostic.scored_count == 2


def test_rerank_only_changes_bounded_prefix(tmp_path: Path) -> None:
    reranker = FixedReranker((-1.0, 1.0))
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
            rerank_enabled=True,
            rerank_top_n=2,
            rerank_weight=1.0,
        ),
        reranker=reranker,
    )
    add_shared_notes(store, index)

    results = service.search(search("shared"))

    assert [hit.note_id for hit in results.hits] == ["b", "a", "c"]
    assert not results.hits[2].rerank_applied


def test_rerank_failure_fails_open_by_default(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
            rerank_enabled=True,
        ),
        reranker=FailingReranker(),
    )
    add_shared_notes(store, index)

    results = service.search(search("shared"))

    assert [hit.note_id for hit in results.hits] == ["a", "b", "c"]
    diagnostic = next(
        item for item in results.route_diagnostics if item.route == "rerank"
    )
    assert diagnostic.status == "unavailable"
    assert diagnostic.candidate_count == 3


def test_rerank_failure_can_be_fail_closed(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
            rerank_enabled=True,
            rerank_fail_open=False,
        ),
        reranker=FailingReranker(),
    )
    add_shared_notes(store, index)

    with pytest.raises(EmbeddingUnavailable):
        service.search(search("shared"))


def test_rerank_timeout_is_reported_and_fails_open(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
            rerank_enabled=True,
        ),
        reranker=TimeoutReranker(),
    )
    add_shared_notes(store, index)

    results = service.search(search("shared"))

    diagnostic = next(
        item for item in results.route_diagnostics if item.route == "rerank"
    )
    assert diagnostic.status == "timeout"
    assert [hit.note_id for hit in results.hits] == ["a", "b", "c"]


def test_rerank_wrong_score_count_fails_open(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
            rerank_enabled=True,
        ),
        reranker=WrongScoreCountReranker(),
    )
    add_shared_notes(store, index)

    results = service.search(search("shared"))

    diagnostic = next(
        item for item in results.route_diagnostics if item.route == "rerank"
    )
    assert diagnostic.status == "unavailable"
    assert "wrong score count" in diagnostic.message
    assert [hit.note_id for hit in results.hits] == ["a", "b", "c"]


def test_missing_rerank_score_is_not_marked_applied(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
            rerank_enabled=True,
            rerank_top_n=3,
        ),
        reranker=FixedReranker((1.0, None, None)),
    )
    add_shared_notes(store, index)

    results = service.search(search("shared"))

    assert [hit.rerank_applied for hit in results.hits] == [
        True,
        False,
        False,
    ]
    diagnostic = next(
        item for item in results.route_diagnostics if item.route == "rerank"
    )
    assert diagnostic.scored_count == 1


def test_disabled_rerank_does_not_call_reranker(tmp_path: Path) -> None:
    reranker = FixedReranker((1.0, 1.0, 1.0))
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(enabled_routes=("memory_fts",)),
        reranker=reranker,
    )
    add_shared_notes(store, index)

    results = service.search(search("shared"))

    assert reranker.calls == 0
    assert all(item.route != "rerank" for item in results.route_diagnostics)


def test_semantic_reranker_uses_memory_vector_cache(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
            rerank_enabled=True,
            rerank_top_n=2,
            rerank_weight=1.0,
            rerank_timeout_seconds=5.0,
        ),
        semantic=True,
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nshared generic value",
        note_id="a",
        now=NOW,
    )
    store.create_note(
        "notes/b.md",
        "# B\n\nshared target value",
        note_id="b",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(search("shared"))

    assert [hit.note_id for hit in results.hits[:2]] == ["b", "a"]
    diagnostic = next(
        item for item in results.route_diagnostics if item.route == "rerank"
    )
    assert diagnostic.status == "ok"
    assert diagnostic.latency_ms is not None
    assert diagnostic.query_embedding_ms is not None


def test_semantic_route_failure_fails_open(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "semantic_memory"),
        ),
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nneedle value",
        note_id="a",
        now=NOW,
    )
    index.rebuild(store)

    def fail_semantic(*args, **kwargs):
        del args, kwargs
        raise sqlite3.OperationalError("broken semantic index")

    monkeypatch.setattr(service, "_semantic_hits", fail_semantic)

    results = service.search(search("needle"))

    assert [hit.note_id for hit in results.hits] == ["a"]
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "semantic_memory"
    )
    assert diagnostic.status == "unavailable"


def test_semantic_busy_is_retryable_and_fails_open(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "semantic_memory"),
        ),
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nneedle value",
        note_id="a",
        now=NOW,
    )
    index.rebuild(store)

    def busy_semantic(*args, **kwargs):
        del args, kwargs
        raise SemanticBusy("all semantic slots are busy")

    monkeypatch.setattr(service, "_semantic_hits", busy_semantic)

    results = service.search(search("needle"))

    assert [hit.note_id for hit in results.hits] == ["a"]
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "semantic_memory"
    )
    assert diagnostic.status == "busy"
    assert diagnostic.retryable
    assert diagnostic.error_class == "SemanticBusy"


def test_retrieval_integrity_error_is_not_swallowed(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_graph"),
            graph_enabled=True,
        ),
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nneedle value",
        note_id="a",
        now=NOW,
    )
    index.rebuild(store)

    def corrupt_graph(*args, **kwargs):
        del args, kwargs
        raise RetrievalIntegrityError("invalid relation schema")

    monkeypatch.setattr(index, "graph_relations", corrupt_graph)

    with pytest.raises(RetrievalIntegrityError):
        service.search(search("needle"))


def test_real_schema_corruption_maps_to_integrity_error(
    tmp_path: Path,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_graph"),
            graph_enabled=True,
        ),
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nneedle value",
        note_id="a",
        now=NOW,
    )
    index.rebuild(store)
    connection = sqlite3.connect(store.workspace.db_path)
    try:
        connection.execute("DROP TABLE note_links")
        connection.commit()
    finally:
        connection.close()

    with pytest.raises(RetrievalIntegrityError):
        service.search(search("needle"))


def test_rerank_policy_validation() -> None:
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(rerank_enabled=True, rerank_top_n=0)
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(rerank_weight=1.1)
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(rerank_timeout_seconds=0)
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(
            minimum_candidates=5,
            maximum_candidates=10,
            rerank_enabled=True,
            rerank_top_n=11,
        )
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(
            minimum_candidates=5,
            maximum_candidates=10,
            relation_seed_limit=11,
        )


def test_candidate_window_does_not_grow_with_cursor() -> None:
    policy = RetrievalPolicy(
        minimum_candidates=6,
        candidate_multiplier=2,
        maximum_candidates=20,
        relation_seed_limit=6,
    )

    assert policy.candidate_limit(3, cursor=0) == 6
    assert policy.candidate_limit(3, cursor=100) == 6
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(
            minimum_candidates=1,
            maximum_candidates=10_000,
            relation_seed_limit=1,
        )


def test_memory_recent_route_orders_explicit_window(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_recent",),
            temporal_enabled=True,
        ),
    )
    store.create_note(
        "notes/older.md",
        "# Older\n\nshared timeline",
        note_id="older",
        now=NOW,
    )
    store.create_note(
        "notes/newer.md",
        "# Newer\n\nshared timeline",
        note_id="newer",
        now=NOW + timedelta(minutes=1),
    )
    index.rebuild(store)

    results = service.search(
        search(
            "shared",
            after=NOW - timedelta(minutes=1),
            before=NOW + timedelta(minutes=2),
        )
    )

    assert [hit.note_id for hit in results.hits] == ["newer", "older"]
    assert all(
        "memory_recent" in {route.route for route in hit.routes}
        for hit in results.hits
    )
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "memory_recent"
    )
    assert diagnostic.status == "ok"
    assert diagnostic.latency_ms is not None


def test_evidence_recent_route_orders_explicit_window(tmp_path: Path) -> None:
    store, _, evidence, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("evidence_recent",),
            temporal_enabled=True,
        ),
    )
    store.append_evidence(
        "session-one",
        "older shared timeline",
        now=NOW,
    )
    store.append_evidence(
        "session-one",
        "newer shared timeline",
        now=NOW + timedelta(minutes=1),
    )
    evidence.rebuild()

    results = service.search(
        search(
            "shared",
            domain=SearchDomain.EVIDENCE,
            after=NOW - timedelta(minutes=1),
            before=NOW + timedelta(minutes=2),
        )
    )

    assert [hit.event_index for hit in results.hits] == [1, 0]
    assert all(
        "evidence_recent" in {route.route for route in hit.routes}
        for hit in results.hits
    )


def test_temporal_route_requires_explicit_window(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_recent",),
            temporal_enabled=True,
        ),
    )
    store.create_note(
        "notes/one.md",
        "# One\n\nshared timeline",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(search("shared"))

    assert results.hits == ()
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "memory_recent"
    )
    assert diagnostic.status == "empty"
    assert "after and before" in diagnostic.message


def test_oversized_temporal_window_keeps_lexical_route(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_recent"),
            temporal_enabled=True,
            temporal_max_window_days=1,
        ),
    )
    store.create_note(
        "notes/one.md",
        "# One\n\nshared timeline",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(
        search(
            "shared",
            after=NOW - timedelta(days=2),
            before=NOW + timedelta(hours=1),
        )
    )

    assert [hit.note_id for hit in results.hits] == ["one"]
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "memory_recent"
    )
    assert diagnostic.status == "unavailable"


def test_memory_recent_applies_lifecycle_and_verification_filters(
    tmp_path: Path,
) -> None:
    current = [NOW + timedelta(minutes=3)]
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_recent",),
            temporal_enabled=True,
        ),
        clock=lambda: current[0],
    )
    store.create_note(
        "notes/active.md",
        "# Active\n\nshared active",
        note_id="active",
        now=NOW,
    )
    store.create_note(
        "notes/expired.md",
        "# Expired\n\nshared expired",
        note_id="expired",
        valid_until=NOW + timedelta(minutes=1),
        now=NOW,
    )
    deleted_evidence = store.append_evidence(
        "deleted-evidence",
        "delete evidence",
        now=NOW,
    )
    store.create_note(
        "notes/deleted.md",
        "# Deleted\n\nshared deleted",
        note_id="deleted",
        evidence_refs=(deleted_evidence,),
        now=NOW,
    )
    store.create_note(
        "notes/changed.md",
        "# Changed\n\nshared old body",
        note_id="changed",
        now=NOW,
    )
    store.delete_note(
        "deleted",
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="deleted",
        evidence_refs=(deleted_evidence,),
        now=NOW + timedelta(minutes=1),
    )
    store.verify_note(
        "changed",
        expected_revision=1,
        now=NOW + timedelta(minutes=1),
    )
    store.update_note(
        "changed",
        "# Changed\n\nshared new body",
        expected_revision=1,
        now=NOW + timedelta(minutes=2),
    )
    index.rebuild(store)

    results = service.search(
        search(
            "shared",
            after=NOW - timedelta(minutes=1),
            before=NOW + timedelta(minutes=5),
        )
    )

    assert [hit.note_id for hit in results.hits] == ["active"]


def test_temporal_route_is_absent_when_disabled(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(enabled_routes=("memory_fts",)),
    )
    store.create_note(
        "notes/one.md",
        "# One\n\nshared timeline",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(
        search(
            "shared",
            after=NOW - timedelta(minutes=1),
            before=NOW + timedelta(minutes=1),
        )
    )

    assert all(item.route != "memory_recent" for item in results.route_diagnostics)


def test_temporal_policy_validation() -> None:
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(temporal_route_limit=0)
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(temporal_max_window_days=367)


def test_memory_hierarchy_enters_rrf_with_parent_and_sibling(
    tmp_path: Path,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_hierarchy"),
            hierarchy_enabled=True,
        ),
    )
    store.create_note(
        "notes/guide.md",
        "# Root\n\nroot body\n\n"
        "## Setup\n\nsetup needle\n\n"
        "## Verify\n\nverify body\n",
        note_id="guide",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(search("needle"))

    assert [hit.heading_path for hit in results.hits] == [
        ("Root", "Setup"),
        ("Root",),
        ("Root", "Verify"),
    ]
    related = {
        hit.heading_path: hit
        for hit in results.hits
        if "memory_hierarchy" in {route.route for route in hit.routes}
    }
    assert related[("Root",)].relation_kind == "heading_parent"
    assert related[("Root", "Verify")].relation_kind == "heading_sibling"
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "memory_hierarchy"
    )
    assert diagnostic.status == "ok"
    assert diagnostic.latency_ms is not None


def test_memory_graph_follows_links_and_backlinks(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_graph"),
            graph_enabled=True,
        ),
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nbridge needle\n\nSee [B](b.md).",
        note_id="a",
        now=NOW,
    )
    store.create_note(
        "notes/b.md",
        "# B\n\noutgoing body",
        note_id="b",
        now=NOW,
    )
    store.create_note(
        "notes/c.md",
        "# C\n\nSee [A](a.md).",
        note_id="c",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(search("needle"))

    graph_hits = [
        hit
        for hit in results.hits
        if "memory_graph" in {route.route for route in hit.routes}
    ]
    assert {hit.note_id for hit in graph_hits} == {"b", "c"}
    assert {
        hit.relation_kind for hit in graph_hits
    } == {"link", "backlink"}
    assert all(hit.related_to is not None for hit in graph_hits)
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "memory_graph"
    )
    assert diagnostic.latency_ms is not None


def test_memory_graph_applies_path_and_time_filters(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_graph"),
            graph_enabled=True,
        ),
    )
    store.create_note(
        "notes/allowed/a.md",
        "# A\n\nbridge needle\n\n"
        "See [Outside](../outside/b.md), [Recent](recent.md), [Old](old.md).",
        note_id="a",
        now=NOW,
    )
    store.create_note(
        "notes/outside/b.md",
        "# Outside\n\noutside body",
        note_id="b",
        now=NOW,
    )
    store.create_note(
        "notes/allowed/recent.md",
        "# Recent\n\nrecent body",
        note_id="recent",
        now=NOW,
    )
    store.create_note(
        "notes/allowed/old.md",
        "# Old\n\nold body",
        note_id="old",
        now=NOW - timedelta(days=2),
    )
    index.rebuild(store)

    results = service.search(
        search(
            "needle",
            path_prefix="notes/allowed",
            after=NOW - timedelta(hours=1),
            before=NOW + timedelta(hours=1),
        )
    )

    graph_hits = [
        hit
        for hit in results.hits
        if "memory_graph" in {route.route for route in hit.routes}
    ]
    assert {hit.note_id for hit in graph_hits} == {"recent"}


def test_memory_graph_failure_fails_open(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_graph"),
            graph_enabled=True,
        ),
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nneedle value",
        note_id="a",
        now=NOW,
    )
    index.rebuild(store)

    def fail_graph(*args, **kwargs):
        del args, kwargs
        raise sqlite3.OperationalError("broken relation index")

    monkeypatch.setattr(index, "graph_relations", fail_graph)

    results = service.search(search("needle"))

    assert [hit.note_id for hit in results.hits] == ["a"]
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "memory_graph"
    )
    assert diagnostic.status == "unavailable"
    assert "broken relation index" in diagnostic.message


def test_temporal_route_failure_fails_open(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_recent"),
            temporal_enabled=True,
        ),
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nneedle value",
        note_id="a",
        now=NOW,
    )
    index.rebuild(store)

    def fail_temporal(*args, **kwargs):
        del args, kwargs
        raise sqlite3.OperationalError("broken temporal query")

    monkeypatch.setattr(service, "_search_memory_recent", fail_temporal)

    results = service.search(
        search(
            "needle",
            after=NOW - timedelta(minutes=1),
            before=NOW + timedelta(minutes=1),
        )
    )

    assert [hit.note_id for hit in results.hits] == ["a"]
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "memory_recent"
    )
    assert diagnostic.status == "unavailable"


def test_duplicate_lexical_and_graph_hit_keeps_relation_provenance(
    tmp_path: Path,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_graph"),
            graph_enabled=True,
        ),
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nshared bridge\n\nSee [B](b.md).",
        note_id="a",
        now=NOW,
    )
    store.create_note(
        "notes/b.md",
        "# B\n\nshared target",
        note_id="b",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(search("shared"))

    hit = next(item for item in results.hits if item.note_id == "b")
    assert {route.route for route in hit.routes} == {
        "memory_fts",
        "memory_graph",
    }
    assert hit.related_to is not None
    assert hit.relation_kind == "link"
    relation = next(
        item
        for item in hit.relations
        if item.route == "memory_graph"
        and item.related_to == hit.related_to
        and item.relation_kind == "link"
    )
    assert relation.distance == 1
    assert relation.weight is not None
    assert {
        "scope",
        "active",
        "not_expired",
        "verification",
        "content_hash",
    }.issubset(relation.lifecycle_filters)
    assert any(
        relation.route == "memory_graph"
        and relation.related_to == hit.related_to
        and relation.relation_kind == "link"
        for relation in hit.relations
    )


def test_real_pagination_keeps_relation_seed_set_stable(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=(
                "memory_fts",
                "semantic_memory",
                "memory_graph",
            ),
            graph_enabled=True,
            relation_seed_limit=1,
            minimum_candidates=1,
            candidate_multiplier=1,
            maximum_candidates=10,
        ),
        semantic=True,
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nshared alpha\n\nSee [Target A](target-a.md).",
        note_id="a",
        now=NOW,
    )
    store.create_note(
        "notes/b.md",
        "# B\n\nshared target\n\nSee [Target B](target-b.md).",
        note_id="b",
        now=NOW,
    )
    for name in ("a", "b"):
        store.create_note(
            f"notes/target-{name}.md",
            f"# Target {name}\n\ntarget body",
            note_id=f"target-{name}",
            now=NOW,
        )
    index.rebuild(store)

    first_page = service.search(search("shared", limit=1, cursor=0))
    second_page = service.search(search("shared", limit=2, cursor=1))

    assert [hit.note_id for hit in first_page.hits] == ["a"]
    graph_hits = [
        hit
        for hit in second_page.hits
        if "memory_graph" in {route.route for route in hit.routes}
    ]
    assert {hit.note_id for hit in graph_hits} == {"target-a"}
    assert all(
        hit.related_to == first_page.hits[0].source_id
        for hit in graph_hits
    )


def test_fixed_page_size_has_no_duplicates_or_gaps(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
            minimum_candidates=6,
            candidate_multiplier=1,
            maximum_candidates=6,
            relation_seed_limit=6,
        ),
    )
    for number in range(6):
        store.create_note(
            f"notes/{number}.md",
            f"# {number}\n\nshared value",
            note_id=str(number),
            now=NOW,
        )
    index.rebuild(store)

    collected = []
    cursor = 0
    while True:
        page = service.search(search("shared", limit=2, cursor=cursor))
        collected.extend(hit.note_id for hit in page.hits)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    baseline = service.search(search("shared", limit=10, cursor=0))
    assert collected == [hit.note_id for hit in baseline.hits]
    assert len(collected) == len(set(collected)) == 6


def test_snapshot_cursor_survives_writes_between_pages(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
            minimum_candidates=8,
            maximum_candidates=8,
            relation_seed_limit=8,
        ),
    )
    for number in range(4):
        store.create_note(
            f"notes/{number}.md",
            f"# {number}\n\nshared value",
            note_id=str(number),
            now=NOW,
        )
    index.rebuild(store)
    expected = service.search(search("shared", limit=8)).hits
    first = service.search(search("shared", limit=2))

    store.create_note(
        "notes/new.md",
        "# New\n\nshared value",
        note_id="new",
        now=NOW + timedelta(minutes=1),
    )
    index.rebuild(store)
    second = service.search(
        search("shared", limit=2, cursor=first.next_cursor or 0)
    )

    assert [hit.note_id for hit in first.hits] == [
        hit.note_id for hit in expected[:2]
    ]
    assert [hit.note_id for hit in second.hits] == [
        hit.note_id for hit in expected[2:4]
    ]
    assert all(hit.note_id != "new" for hit in second.hits)
    assert second.cursor_status == "ok"
    assert first.snapshot_bytes_estimated is not None
    assert second.snapshot_bytes_estimated == first.snapshot_bytes_estimated


def test_snapshot_cursor_rejects_stale_or_mismatched_requests(
    tmp_path: Path,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        cursor_snapshot_ttl_seconds=0.01,
    )
    for number in range(4):
        store.create_note(
            f"notes/{number}.md",
            f"# {number}\n\nshared value",
            note_id=str(number),
            now=NOW,
        )
    index.rebuild(store)

    stale = service.search(search("shared", cursor=42 * 10_000))
    assert stale.cursor_status == "stale"
    assert stale.hits == ()

    first = service.search(search("shared", limit=2))
    mismatched = service.search(
        search("different", limit=2, cursor=first.next_cursor or 0)
    )
    assert mismatched.cursor_status == "stale"

    time.sleep(0.02)
    expired = service.search(
        search("shared", limit=2, cursor=first.next_cursor or 0)
    )
    assert expired.cursor_status == "stale"


def test_legacy_cursor_below_snapshot_boundary_is_not_stale(
    tmp_path: Path,
) -> None:
    store, index, _, service = make_service(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\nshared value",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)

    result = service.search(search("shared", cursor=9_999))

    assert result.cursor_status == "ok"
    assert result.next_cursor is None
    assert result.hits == ()


def test_snapshot_byte_budget_refuses_oversized_snapshot(
    tmp_path: Path,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        cursor_snapshot_bytes_limit=1,
    )
    for number in range(3):
        store.create_note(
            f"notes/{number}.md",
            f"# {number}\n\nshared value",
            note_id=str(number),
            now=NOW,
        )
    index.rebuild(store)

    first = service.search(search("shared", limit=1))

    assert first.next_cursor is None
    assert first.snapshot_bytes_estimated is not None
    assert first.snapshot_bytes_estimated > 1
    assert service._cursor_snapshots == {}
    assert any(
        item.route == "cursor"
        and item.error_class == "SnapshotBudgetExceeded"
        for item in first.route_diagnostics
    )


def test_snapshot_count_limit_evicts_oldest_idle_snapshot(
    tmp_path: Path,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        cursor_snapshot_limit=1,
    )
    for number in range(5):
        store.create_note(
            f"notes/{number}.md",
            f"# {number}\n\nshared value",
            note_id=str(number),
            now=NOW,
        )
    index.rebuild(store)

    first = service.search(search("shared", limit=1))
    service.search(search("shared", limit=1))
    evicted = service.search(
        search("shared", limit=1, cursor=first.next_cursor or 0)
    )

    assert first.next_cursor is not None
    assert evicted.cursor_status == "stale"


def test_link_relation_generation_rejects_stale_rows(tmp_path: Path) -> None:
    store, index, _, _ = make_service(tmp_path)
    store.create_note(
        "notes/a.md",
        "# A\n\nSee [B](b.md).",
        note_id="a",
        now=NOW,
    )
    store.create_note(
        "notes/b.md",
        "# B\n\nbody",
        note_id="b",
        now=NOW,
    )
    index.rebuild(store)
    generation = index.link_graph_generation()

    relations = index.graph_relations(("a",), limit=10)
    assert generation > 0
    assert relations
    assert relations[0].generation == generation
    assert relations[0].weight == 1.0

    connection = sqlite3.connect(store.workspace.db_path)
    try:
        connection.execute(
            "UPDATE note_links SET generation = ?",
            (generation - 1,),
        )
        connection.commit()
    finally:
        connection.close()

    assert index.graph_relations(("a",), limit=10) == ()


def test_memory_graph_excludes_deleted_superseded_and_changed_targets(
    tmp_path: Path,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_graph"),
            graph_enabled=True,
        ),
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nbridge needle\n\n"
        "See [Deleted](deleted.md), [Superseded](superseded.md), "
        "[Changed](changed.md).",
        note_id="a",
        now=NOW,
    )
    target_refs = {}
    for name in ("deleted", "superseded", "changed"):
        target_refs[name] = store.append_evidence(
            f"{name}-evidence",
            f"{name} evidence",
            now=NOW,
        )
        store.create_note(
            f"notes/{name}.md",
            f"# {name}\n\n{name} body",
            note_id=name,
            evidence_refs=(target_refs[name],),
            now=NOW,
        )
    store.create_note(
        "notes/successor.md",
        "# Successor\n\nsuccessor body",
        note_id="successor",
        now=NOW,
    )
    index.rebuild(store)

    store.delete_note(
        "deleted",
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="deleted",
        evidence_refs=(target_refs["deleted"],),
        now=NOW + timedelta(minutes=1),
    )
    store.supersede_note(
        "superseded",
        "successor",
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="superseded",
        evidence_refs=(target_refs["superseded"],),
        now=NOW + timedelta(minutes=2),
    )
    store.verify_note(
        "changed",
        expected_revision=1,
        now=NOW + timedelta(minutes=3),
    )
    store.update_note(
        "changed",
        "# changed\n\nchanged body with new hash",
        expected_revision=1,
        now=NOW + timedelta(minutes=4),
    )

    results = service.search(search("needle"))

    assert [hit.note_id for hit in results.hits] == ["a"]


def test_superseded_by_direction_and_inactive_seed_exclusion(
    tmp_path: Path,
) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_graph"),
            graph_enabled=True,
        ),
    )
    old_evidence = store.append_evidence(
        "old-evidence",
        "old supersession evidence",
        now=NOW,
    )
    store.create_note(
        "notes/old.md",
        "# Old\n\nshared old value",
        note_id="old",
        evidence_refs=(old_evidence,),
        now=NOW,
    )
    store.create_note(
        "notes/new.md",
        "# New\n\nshared new value",
        note_id="new",
        now=NOW,
    )
    index.rebuild(store)
    store.supersede_note(
        "old",
        "new",
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="replacement",
        evidence_refs=(old_evidence,),
        now=NOW + timedelta(minutes=1),
    )

    old_relations = index.graph_relations(("old",), limit=10)
    supersession = next(
        relation
        for relation in old_relations
        if relation.kind == "superseded_by"
    )
    assert supersession.source_note_id == "old"
    assert supersession.target_note_id == "new"
    assert supersession.weight == 1.1
    assert all(
        not (
            relation.kind == "superseded_by"
            and relation.source_note_id == "new"
        )
        for relation in index.graph_relations(("new",), limit=10)
    )

    results = service.search(search("shared"))

    assert [hit.note_id for hit in results.hits] == ["new"]
    assert all(
        hit.note_id != "old"
        for hit in results.hits
    )


def test_memory_graph_skips_invisible_target(tmp_path: Path) -> None:
    current = [NOW]
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_graph"),
            graph_enabled=True,
        ),
        clock=lambda: current[0],
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nbridge needle\n\nSee [B](b.md).",
        note_id="a",
        now=NOW,
    )
    store.create_note(
        "notes/b.md",
        "# B\n\noutgoing body",
        note_id="b",
        valid_until=NOW + timedelta(minutes=1),
        now=NOW,
    )
    index.rebuild(store)
    current[0] = NOW + timedelta(minutes=2)

    results = service.search(search("needle"))

    assert [hit.note_id for hit in results.hits] == ["a"]
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "memory_graph"
    )
    assert diagnostic.status == "empty"


def test_memory_graph_uses_rebuilt_links(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_graph"),
            graph_enabled=True,
        ),
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nbridge needle\n\nSee [B](b.md).",
        note_id="a",
        now=NOW,
    )
    store.create_note(
        "notes/b.md",
        "# B\n\noutgoing body",
        note_id="b",
        now=NOW,
    )
    index.rebuild(store)
    assert "b" in {
        hit.note_id for hit in service.search(search("needle")).hits
    }

    store.update_note(
        "a",
        "# A\n\nbridge needle",
        expected_revision=1,
        now=NOW + timedelta(minutes=1),
    )
    index.rebuild(store)

    assert [hit.note_id for hit in service.search(search("needle")).hits] == ["a"]


def test_memory_hierarchy_depth_bounds_children(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_hierarchy"),
            hierarchy_enabled=True,
            hierarchy_depth=1,
        ),
    )
    store.create_note(
        "notes/deep.md",
        "# Root\n\nroot body\n\n"
        "## Child\n\nchild needle\n\n"
        "### Grandchild\n\ngrandchild body\n\n"
        "#### Great\n\ngreat body",
        note_id="deep",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(search("needle"))

    assert {hit.heading_path for hit in results.hits} == {
        ("Root", "Child"),
        ("Root",),
        ("Root", "Child", "Grandchild"),
    }
    assert ("Root", "Child", "Grandchild", "Great") not in {
        hit.heading_path for hit in results.hits
    }


def test_memory_hierarchy_reports_expansion_distance(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts", "memory_hierarchy"),
            hierarchy_enabled=True,
            hierarchy_depth=2,
        ),
    )
    store.create_note(
        "notes/distance.md",
        "# Root\n\nroot needle\n\n"
        "## Child\n\nchild body\n\n"
        "### Grandchild\n\ngrandchild body",
        note_id="distance",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(search("needle"))

    grandchild = next(
        hit
        for hit in results.hits
        if hit.heading_path == ("Root", "Child", "Grandchild")
    )
    relation = next(
        item
        for item in grandchild.relations
        if item.route == "memory_hierarchy"
    )
    assert relation.distance == 2


def test_evidence_hierarchy_adds_child_elements_before_rrf(
    tmp_path: Path,
) -> None:
    store, _, evidence, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("evidence_event_fts", "evidence_hierarchy"),
            hierarchy_enabled=True,
        ),
    )
    store.append_evidence(
        "session-one",
        "RootWebArea 'Catalog needle'\n"
        "State: 0\n"
        "Accessibility tree:\n"
        "  main '', visible\n"
        "    button 'Ship', clickable, visible",
        kind="benchmark_trajectory",
        now=NOW,
    )
    evidence.rebuild()

    results = service.search(search("needle", domain=SearchDomain.EVIDENCE))

    element_hits = [
        hit
        for hit in results.hits
        if hit.document_type == "element"
    ]
    assert element_hits
    assert all(
        hit.relation_kind == "element_child"
        for hit in element_hits
    )
    assert all(
        "evidence_hierarchy" in {route.route for route in hit.routes}
        for hit in element_hits
    )
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "evidence_hierarchy"
    )
    assert diagnostic.latency_ms is not None


def test_evidence_hierarchy_parent_and_siblings_stay_in_scope(
    tmp_path: Path,
) -> None:
    store, _, evidence, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=(
                "evidence_element_fts",
                "evidence_hierarchy",
            ),
            hierarchy_enabled=True,
        ),
    )
    for session_id, sibling in (
        ("session-one", "One sibling"),
        ("session-two", "Two sibling"),
    ):
        store.append_evidence(
            session_id,
            f"RootWebArea '{session_id}'\n"
            "State: 0\n"
            "Accessibility tree:\n"
            "  main '', visible\n"
            "    button 'Ship', clickable, visible\n"
            f"    button '{sibling}', clickable, visible",
            kind="benchmark_trajectory",
            now=NOW,
        )
    evidence.rebuild()

    results = service.search(
        search(
            "Ship",
            domain=SearchDomain.EVIDENCE,
            limit=20,
        )
    )

    hierarchy_hits = [
        hit
        for hit in results.hits
        if "evidence_hierarchy" in {route.route for route in hit.routes}
    ]
    assert {hit.session_id for hit in hierarchy_hits} == {
        "session-one",
        "session-two",
    }
    for hit in hierarchy_hits:
        relation_kinds = {
            relation.relation_kind
            for relation in hit.relations
            if relation.route == "evidence_hierarchy"
        }
        assert {"event_parent", "element_sibling"}.issubset(relation_kinds)
        assert all(
            relation.distance == 1
            and "scope" in relation.lifecycle_filters
            and "session_parent" in relation.lifecycle_filters
            for relation in hit.relations
            if relation.route == "evidence_hierarchy"
        )


def test_evidence_hierarchy_failure_fails_open(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store, _, evidence, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("evidence_event_fts", "evidence_hierarchy"),
            hierarchy_enabled=True,
        ),
    )
    store.append_evidence(
        "session-one",
        "RootWebArea 'Catalog needle'\n"
        "State: 0\n"
        "Accessibility tree:\n"
        "  main '', visible\n"
        "    button 'Ship', clickable, visible",
        kind="benchmark_trajectory",
        now=NOW,
    )
    evidence.rebuild()

    def fail_elements(*args, **kwargs):
        del args, kwargs
        raise sqlite3.OperationalError("broken element index")

    monkeypatch.setattr(evidence, "elements_for_parent", fail_elements)

    results = service.search(search("needle", domain=SearchDomain.EVIDENCE))

    assert len(results.hits) == 1
    assert results.hits[0].document_type == "event"
    diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "evidence_hierarchy"
    )
    assert diagnostic.status == "unavailable"


def test_relation_routes_are_absent_when_disabled(tmp_path: Path) -> None:
    store, index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("memory_fts",),
        ),
    )
    store.create_note(
        "notes/guide.md",
        "# Root\n\nroot body\n\n## Setup\n\nsetup needle",
        note_id="guide",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(search("needle"))

    assert all(
        item.route not in {"memory_hierarchy", "memory_graph"}
        for item in results.route_diagnostics
    )


def test_relation_policy_validation() -> None:
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(hierarchy_depth=0)
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(hierarchy_route_limit=0)
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(graph_route_limit=0)


def test_relation_contribution_keeps_score_compatibility_alias() -> None:
    relation = RelationContribution(
        route="memory_graph",
        related_to="seed",
        relation_kind="link",
        weight=0.75,
    )

    assert relation.score == 0.75

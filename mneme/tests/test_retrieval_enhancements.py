from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mneme import (
    EvidenceIndex,
    InvalidRecordError,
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
    )
    return store, index, evidence, service


def search(
    query: str,
    *,
    domain: SearchDomain = SearchDomain.MEMORY,
    after: datetime | None = None,
    before: datetime | None = None,
) -> SearchRequest:
    return SearchRequest(
        query=query,
        domain=domain,
        limit=5,
        excerpt_chars=120,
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
    assert diagnostic.query_embedding_ms is not None


def test_rerank_policy_validation() -> None:
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(rerank_enabled=True, rerank_top_n=0)
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(rerank_weight=1.1)
    with pytest.raises(InvalidRecordError):
        RetrievalPolicy(rerank_timeout_seconds=0)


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

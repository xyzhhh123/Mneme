from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mneme import (
    EvidenceIndex,
    InvalidRecordError,
    MemoryIndex,
    MemoryScope,
    MemoryStore,
    RetrievalService,
    RetrievalPolicy,
    ScopeWorkspace,
    SearchDomain,
    SearchRequest,
)

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=1)


def make_service(
    home: Path,
) -> tuple[MemoryStore, MemoryIndex, EvidenceIndex, RetrievalService]:
    store = MemoryStore(
        ScopeWorkspace(home / "project-one"),
        MemoryScope.PROJECT,
        "project-one",
    )
    index = MemoryIndex(store.workspace)
    evidence_index = EvidenceIndex(store.workspace)
    service = RetrievalService(store, index, evidence_index)
    return store, index, evidence_index, service


def request(
    query: str,
    domain: SearchDomain = SearchDomain.MEMORY,
    *,
    limit: int = 5,
    cursor: int = 0,
    match_mode: str = "all",
) -> SearchRequest:
    return SearchRequest(
        query=query,
        domain=domain,
        limit=limit,
        excerpt_chars=120,
        cursor=cursor,
        match_mode=match_mode,
    )


def test_memory_search_returns_anchor_and_bounded_read(tmp_path: Path) -> None:
    store, index, _, service = make_service(tmp_path)
    store.create_note(
        "notes/windows.md",
        "# Windows Sandbox\n\nThe AppContainer backend requires a capability token.\n",
        note_id="windows",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(request("AppContainer"))

    assert len(results.hits) == 1
    hit = results.hits[0]
    assert hit.domain is SearchDomain.MEMORY
    assert hit.note_id == "windows"
    assert hit.path == "notes/windows.md"
    assert hit.line_start == 1
    assert hit.line_end == 3
    assert "AppContainer" in hit.excerpt
    assert [route.route for route in hit.routes] == ["memory_fts"]

    read = service.read_memory(
        "windows",
        line_start=1,
        line_end=3,
        max_chars=30,
    )
    assert read.truncated
    assert len(read.content) == 30


def test_memory_search_filters_deleted_even_with_stale_index(tmp_path: Path) -> None:
    store, index, _, service = make_service(tmp_path)
    evidence = store.append_evidence(
        "delete-evidence",
        "Deleted memory no longer applies",
        now=NOW,
    )
    store.create_note(
        "notes/one.md",
        "# One\n\nsecret needle\n",
        note_id="one",
        evidence_refs=(evidence,),
        now=NOW,
    )
    index.rebuild(store)
    store.delete_note(
        "one",
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="deleted",
        now=LATER,
    )

    results = service.search(request("needle"))

    assert results.hits == ()


def test_search_is_deterministic(tmp_path: Path) -> None:
    store, index, _, service = make_service(tmp_path)
    store.create_note(
        "notes/b.md",
        "# B\n\nshared query\n",
        note_id="b",
        now=NOW,
    )
    store.create_note(
        "notes/a.md",
        "# A\n\nshared query\n",
        note_id="a",
        now=NOW,
    )
    index.rebuild(store)

    first = service.search(request("shared")).hits
    second = service.search(request("shared")).hits

    assert first == second
    assert [hit.path for hit in first] == ["notes/a.md", "notes/b.md"]


def test_explicit_or_and_invalid_fts_characters_are_safe(tmp_path: Path) -> None:
    store, index, _, service = make_service(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\nalpha value\n\n## Two\n\nbeta value\n",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(request("alpha OR beta"))
    assert len(results.hits) == 2
    assert service.search(request("(((")).hits == ()


def test_any_match_mode_relaxes_strict_terms(tmp_path: Path) -> None:
    store, index, _, service = make_service(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\nalpha only\n",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)

    strict = service.search(request("alpha beta"))
    relaxed = service.search(request("alpha beta", match_mode="any"))

    assert strict.hits == ()
    assert len(relaxed.hits) == 1
    assert relaxed.hits[0].note_id == "one"


def test_evidence_search_and_read(tmp_path: Path) -> None:
    store, _, evidence_index, service = make_service(tmp_path)
    store.append_evidence(
        "session-one",
        "npm ERR! EACCES permission denied",
        kind="tool_result",
        now=NOW,
    )
    store.append_evidence(
        "session-one",
        "tests passed",
        kind="tool_result",
        now=LATER,
    )
    evidence_index.rebuild()

    results = service.search(request("EACCES", SearchDomain.EVIDENCE))

    assert len(results.hits) == 1
    hit = results.hits[0]
    assert hit.session_id == "session-one"
    assert hit.event_index == 0
    assert hit.kind == "tool_result"

    read = service.read_evidence(
        "session-one",
        0,
        hit.content_hash,
        max_chars=200,
    )
    assert "EACCES" in read.content
    assert not read.truncated


def test_evidence_read_is_bounded(tmp_path: Path) -> None:
    store, _, evidence_index, service = make_service(tmp_path)
    store.append_evidence(
        "session-one",
        "permission " * 20,
        now=NOW,
    )
    evidence_index.rebuild()
    hit = service.search(
        request("permission", SearchDomain.EVIDENCE)
    ).hits[0]

    read = service.read_evidence(
        "session-one",
        0,
        hit.content_hash,
        max_chars=20,
    )

    assert read.truncated
    assert len(read.content) == 20


def test_search_cursor_paginates_memory_results(tmp_path: Path) -> None:
    store, index, _, service = make_service(tmp_path)
    for name in ("a", "b", "c"):
        store.create_note(
            f"notes/{name}.md",
            f"# {name}\n\nshared cursor",
            note_id=name,
            now=NOW,
        )
    index.rebuild(store)

    first = service.search(request("shared", limit=2))
    second = service.search(
        request("shared", limit=2, cursor=first.next_cursor or 0)
    )

    assert len(first.hits) == 2
    assert first.next_cursor is not None
    assert len(second.hits) == 1
    assert second.next_cursor is None


def test_cjk_search_uses_trigram_index(tmp_path: Path) -> None:
    store, index, _, service = make_service(tmp_path)
    store.create_note(
        "notes/chinese.md",
        "# 项目约定\n\n使用 pnpm 安装依赖。",
        note_id="chinese",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(request("安装依赖"))

    assert len(results.hits) == 1
    assert results.hits[0].note_id == "chinese"


def test_search_request_rejects_unsafe_or_unbounded_filters() -> None:
    with pytest.raises(InvalidRecordError):
        SearchRequest(
            query="x",
            domain=SearchDomain.MEMORY,
            limit=1,
            excerpt_chars=10,
            path_prefix="../outside",
        )
    with pytest.raises(InvalidRecordError):
        SearchRequest(
            query="x",
            domain=SearchDomain.EVIDENCE,
            limit=1,
            excerpt_chars=10,
            session_ids=tuple(f"s-{index}" for index in range(17)),
        )
    with pytest.raises(InvalidRecordError):
        SearchRequest(
            query="x",
            domain=SearchDomain.EVIDENCE,
            limit=1,
            excerpt_chars=10,
            after=NOW,
            before=NOW + timedelta(days=367),
        )
    with pytest.raises(InvalidRecordError):
        SearchRequest(
            query="x",
            domain=SearchDomain.MEMORY,
            limit=1,
            excerpt_chars=10,
            session_ids=("session-one",),
        )
    with pytest.raises(InvalidRecordError):
        SearchRequest(
            query="x",
            domain=SearchDomain.EVIDENCE,
            limit=1,
            excerpt_chars=10,
            path_prefix="notes",
        )
    with pytest.raises(InvalidRecordError):
        SearchRequest(
            query="x",
            domain=SearchDomain.MEMORY,
            limit=1,
            excerpt_chars=10,
            after=NOW,
        )
    with pytest.raises(InvalidRecordError):
        SearchRequest(
            query="x",
            domain=SearchDomain.MEMORY,
            limit=1,
            excerpt_chars=10,
            path_prefix="C:/Windows",
        )


def test_cursor_cannot_bypass_candidate_budget() -> None:
    policy = RetrievalPolicy()

    assert policy.candidate_limit(1, 10_000) <= policy.maximum_candidates

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import threading
import time

import pytest

from mneme import (
    EvidenceIndex,
    MemoryIndex,
    MemoryScope,
    MemoryStore,
    RetrievalPolicy,
    RouteBudget,
    RetrievalService,
    ScopeWorkspace,
    SearchDomain,
    SearchRequest,
    SearchHit,
    RouteContribution,
    SemanticIndex,
    SemanticBusy,
    SemanticPrebuildCoordinator,
)
from mneme.ai.embeddings import (
    EmbeddingUnavailable,
    OpenAICompatEmbeddingProvider,
)

NOW = datetime(2026, 11, 30, tzinfo=timezone.utc)


class FakeEmbedder:
    dimensions = 4

    def __init__(
        self,
        *,
        fail: bool = False,
        identity: str = "fake:4",
    ) -> None:
        self.fail = fail
        self.identity = identity
        self.calls = 0

    def embed(self, texts, *, timeout_seconds=None):
        del timeout_seconds
        self.calls += 1
        if self.fail:
            raise EmbeddingUnavailable("test provider unavailable")
        return tuple(self._vector(text) for text in texts)

    def _vector(self, text: str) -> tuple[float, ...]:
        lowered = text.casefold()
        if "meaning" in lowered or "hidden" in lowered or "needle" in lowered:
            return (1.0, 0.0, 0.0, 0.0)
        return (0.0, 1.0, 0.0, 0.0)


class ConcurrentEmbedder:
    dimensions = 4
    identity = "concurrent:4"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.calls = 0

    def embed_documents(self, texts, *, timeout_seconds=None):
        del timeout_seconds
        with self._lock:
            self.active += 1
            self.calls += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.05)
        with self._lock:
            self.active -= 1
        return tuple((1.0, 0.0, 0.0, 0.0) for _ in texts)


def make_service(
    home: Path,
    *,
    provider: FakeEmbedder | ConcurrentEmbedder | None = None,
    policy: RetrievalPolicy | None = None,
    clock=None,
    max_chars_per_document: int = 12_000,
    batch_size: int = 32,
    max_concurrency: int = 4,
    max_vector_bytes: int = 64 * 1024 * 1024,
    kept_index_enabled: bool = True,
    process_vector_budget_bytes: int = 256 * 1024 * 1024,
):
    store = MemoryStore(
        ScopeWorkspace(home / "project"),
        MemoryScope.PROJECT,
        "project",
    )
    index = MemoryIndex(store.workspace)
    evidence_index = EvidenceIndex(store.workspace)
    semantic = SemanticIndex(
        workspace=store.workspace,
        store=store,
        memory_index=index,
        evidence_index=evidence_index,
        provider=provider or FakeEmbedder(),
        max_chars_per_document=max_chars_per_document,
        batch_size=batch_size,
        max_concurrency=max_concurrency,
        max_vector_bytes=max_vector_bytes,
        prebuild_on_write=False,
        kept_index_enabled=kept_index_enabled,
        process_vector_budget_bytes=process_vector_budget_bytes,
    )
    service = RetrievalService(
        store,
        index,
        evidence_index,
        semantic_index=semantic,
        policy=policy or RetrievalPolicy(),
        clock=clock,
    )
    return store, index, evidence_index, semantic, service


def request(query: str, domain: SearchDomain = SearchDomain.MEMORY) -> SearchRequest:
    return SearchRequest(
        query=query,
        domain=domain,
        limit=5,
        excerpt_chars=200,
    )


def test_semantic_route_recalls_a_document_missing_from_fts(tmp_path: Path) -> None:
    provider = FakeEmbedder()
    store, index, _, _, service = make_service(tmp_path, provider=provider)
    store.create_note(
        "notes/hidden.md",
        "# Hidden\n\nhidden concept lives here",
        note_id="hidden",
        now=NOW,
    )
    index.rebuild(store)

    first = service.search(request("meaning"))
    second = service.search(request("meaning"))

    assert [hit.note_id for hit in first.hits] == ["hidden"]
    assert "semantic_memory" in {route.route for route in first.hits[0].routes}
    semantic_diagnostic = next(
        item for item in first.route_diagnostics if item.route == "semantic_memory"
    )
    assert semantic_diagnostic.candidate_count == 1
    assert semantic_diagnostic.query_embedding_ms is not None
    assert semantic_diagnostic.backfill_attempted in {0, 1}
    assert semantic_diagnostic.backfill_succeeded <= (
        semantic_diagnostic.backfill_attempted
    )
    assert second.hits[0].note_id == "hidden"
    assert provider.calls == 2


def test_evidence_rebuild_invalidates_semantic_document_view(
    tmp_path: Path,
) -> None:
    store, index, evidence_index, semantic, service = make_service(tmp_path)
    store.create_note(
        "notes/warm.md",
        "# Warm\n\nhidden memory concept",
        note_id="warm",
        now=NOW,
    )
    index.rebuild(store)
    service.search(request("meaning"))
    before = evidence_index.evidence_generation()

    store.append_evidence(
        "session-one",
        "hidden evidence needle",
        now=NOW,
    )
    evidence_index.rebuild()

    assert evidence_index.evidence_generation() > before
    results = service.search(request("needle", SearchDomain.EVIDENCE))
    assert [hit.session_id for hit in results.hits] == ["session-one"]
    assert semantic.generation_snapshot().evidence > before


def test_semantic_document_cache_refreshes_only_changed_domain(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store, index, evidence, semantic, service = make_service(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden memory",
        note_id="one",
        now=NOW,
    )
    store.append_evidence(
        "session-one",
        "hidden evidence",
        now=NOW,
    )
    index.rebuild(store)
    evidence.rebuild()
    service.search(request("meaning"))
    memory_reads = 0
    evidence_reads = 0
    original_memory = semantic._read_memory_documents
    original_evidence = semantic._read_evidence_documents

    def read_memory():
        nonlocal memory_reads
        memory_reads += 1
        return original_memory()

    def read_evidence():
        nonlocal evidence_reads
        evidence_reads += 1
        return original_evidence()

    monkeypatch.setattr(semantic, "_read_memory_documents", read_memory)
    monkeypatch.setattr(semantic, "_read_evidence_documents", read_evidence)
    store.update_note(
        "one",
        "# One\n\nhidden memory updated",
        expected_revision=1,
        now=NOW + timedelta(minutes=1),
    )
    index.rebuild(store)

    semantic._ensure_documents()

    assert memory_reads == 1
    assert evidence_reads == 0


def test_semantic_epoch_bump_invalidates_both_domains(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store, index, evidence, semantic, service = make_service(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden memory",
        note_id="one",
        now=NOW,
    )
    store.append_evidence(
        "session-one",
        "hidden evidence",
        now=NOW,
    )
    index.rebuild(store)
    evidence.rebuild()
    service.search(request("meaning"))
    memory_reads = 0
    evidence_reads = 0
    original_memory = semantic._read_memory_documents
    original_evidence = semantic._read_evidence_documents

    def read_memory():
        nonlocal memory_reads
        memory_reads += 1
        return original_memory()

    def read_evidence():
        nonlocal evidence_reads
        evidence_reads += 1
        return original_evidence()

    monkeypatch.setattr(semantic, "_read_memory_documents", read_memory)
    monkeypatch.setattr(semantic, "_read_evidence_documents", read_evidence)
    before = semantic.generation_snapshot().epoch

    after = semantic.bump_epoch()
    semantic._ensure_documents()

    assert after > before
    assert memory_reads == 1
    assert evidence_reads == 1


def test_semantic_document_space_is_reused(tmp_path: Path) -> None:
    store, index, _, semantic, service = make_service(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)
    semantic.prebuild_documents(deadline=time.monotonic() + 5)

    assert [hit.note_id for hit in service.search(request("meaning")).hits] == [
        "one"
    ]
    first_builds = semantic.space_status()["builds"]
    assert [hit.note_id for hit in service.search(request("meaning")).hits] == [
        "one"
    ]

    assert semantic.space_status()["builds"] == first_builds
    assert semantic.space_status()["cached"] is True


def test_disabling_kept_semantic_index_uses_legacy_path(
    tmp_path: Path,
) -> None:
    store, index, _, semantic, service = make_service(
        tmp_path,
        kept_index_enabled=False,
    )
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)

    assert [hit.note_id for hit in service.search(request("meaning")).hits] == [
        "one"
    ]
    assert semantic.space_status()["builds"] == 0
    assert semantic.space_status()["cached"] is False


def test_process_space_registry_reuses_same_scope_snapshot(
    tmp_path: Path,
) -> None:
    store, index, evidence, first_semantic, first_service = make_service(
        tmp_path
    )
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)
    first_semantic.prebuild_documents(deadline=time.monotonic() + 5)
    first_service.search(request("meaning"))

    second_semantic = SemanticIndex(
        workspace=store.workspace,
        store=store,
        memory_index=index,
        evidence_index=evidence,
        provider=FakeEmbedder(),
        prebuild_on_write=False,
    )
    second_service = RetrievalService(
        store,
        index,
        evidence,
        semantic_index=second_semantic,
    )
    second_service.search(request("meaning"))

    assert second_semantic.space_status()["builds"] == 0
    assert second_semantic.space_registry.status()["spaces"] >= 1


def test_process_space_budget_evicts_idle_scope_space(
    tmp_path: Path,
) -> None:
    first_store, first_index, _, first_semantic, first_service = make_service(
        tmp_path / "first",
        max_vector_bytes=1024 * 1024,
    )
    first_store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    first_index.rebuild(first_store)
    first_semantic.prebuild_documents(deadline=time.monotonic() + 5)
    first_service.search(request("meaning"))
    space_bytes = int(first_semantic.space_status()["bytes"])

    second_store, second_index, _, second_semantic, second_service = make_service(
        tmp_path / "second",
        max_vector_bytes=1024 * 1024,
        process_vector_budget_bytes=space_bytes,
    )
    second_store.create_note(
        "notes/two.md",
        "# Two\n\nhidden concept",
        note_id="two",
        now=NOW,
    )
    second_index.rebuild(second_store)
    second_semantic.prebuild_documents(deadline=time.monotonic() + 5)
    second_service.search(request("meaning"))

    status = second_semantic.space_registry.status()
    assert status["spaces"] == 1
    assert status["evictions"] > 0
    assert status["bytes"] <= space_bytes


def test_generation_change_during_build_is_not_kept(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store, index, _, semantic, _ = make_service(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)
    original_read = semantic._read_vectors
    changed = False

    def read_and_mutate(hashes, *, identity):
        nonlocal changed
        result = original_read(hashes, identity=identity)
        if not changed:
            changed = True
            store.create_note(
                "notes/two.md",
                "# Two\n\nanother concept",
                note_id="two",
                now=NOW + timedelta(minutes=1),
            )
            index.rebuild(store)
        return result

    monkeypatch.setattr(semantic, "_read_vectors", read_and_mutate)
    space = semantic._acquire_document_space(
        deadline=time.monotonic() + 5
    )
    try:
        assert space.retired
        assert semantic.space_registry._spaces.get(space.key) is None
    finally:
        semantic._release_document_space(space)


def test_leased_semantic_space_survives_replacement(tmp_path: Path) -> None:
    store, index, _, semantic, _ = make_service(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)

    lease = semantic._lease_document_space(
        deadline=time.monotonic() + 5
    )
    old_space = lease.__enter__()
    try:
        store.create_note(
            "notes/two.md",
            "# Two\n\nanother concept",
            note_id="two",
            now=NOW,
        )
        index.rebuild(store)
        before_bytes = semantic.space_registry.status()["bytes"]
        new_space = semantic._acquire_document_space(
            deadline=time.monotonic() + 5
        )
        try:
            assert old_space.retired
            assert old_space.lease_count == 1
            assert new_space is not old_space
            assert (
                semantic.space_registry.status()["bytes"]
                >= before_bytes + new_space.estimated_bytes
            )
        finally:
            semantic._release_document_space(new_space)
    finally:
        lease.__exit__(None, None, None)

    assert old_space.lease_count == 0


def test_registry_reports_active_lease_count(tmp_path: Path) -> None:
    store, index, _, semantic, _ = make_service(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)
    registry = semantic.space_registry
    before_active = registry.status()["leases"]
    before_total = registry.status()["leases_total"]

    with semantic._lease_document_space(deadline=time.monotonic() + 5):
        assert registry.status()["leases"] == before_active + 1

    assert registry.status()["leases"] == before_active
    assert registry.status()["leases_total"] == before_total + 1


def test_backfill_rechecks_space_budget_after_vector_growth(
    tmp_path: Path,
) -> None:
    store, index, _, semantic, service = make_service(
        tmp_path,
        max_vector_bytes=1024 * 1024,
    )
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)
    initial_space = semantic._acquire_document_space(
        deadline=time.monotonic() + 5
    )
    initial_bytes = initial_space.estimated_bytes
    semantic._release_document_space(initial_space)
    semantic.space_registry.retire(initial_space)
    semantic.max_vector_bytes = initial_bytes + 1

    results = service.search(request("meaning"))

    assert [hit.note_id for hit in results.hits] == ["one"]
    assert semantic.space_status()["cached"] is False
    assert semantic.space_registry.status()["evictions"] > 0


def test_semantic_heavy_gate_saturation_raises_busy(
    tmp_path: Path,
) -> None:
    _, _, _, semantic, _ = make_service(tmp_path, max_concurrency=1)
    assert semantic._heavy_gate.acquire(timeout=1)
    try:
        with pytest.raises(SemanticBusy):
            with semantic._lease_document_space(
                deadline=time.monotonic() + 0.01
            ):
                pass
    finally:
        semantic._heavy_gate.release()


def test_semantic_space_over_budget_is_not_cached(tmp_path: Path) -> None:
    store, index, _, semantic, service = make_service(
        tmp_path,
        max_vector_bytes=1,
    )
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)
    semantic.prebuild_documents(deadline=time.monotonic() + 5)

    assert [hit.note_id for hit in service.search(request("meaning")).hits] == [
        "one"
    ]
    status = semantic.space_status()
    assert status["cached"] is False
    assert status["evictions"] > 0


def test_semantic_route_excludes_expired_memory(tmp_path: Path) -> None:
    current = [NOW]
    provider = FakeEmbedder()
    store, index, _, _, service = make_service(
        tmp_path,
        provider=provider,
        clock=lambda: current[0],
    )
    store.create_note(
        "notes/expiring.md",
        "# Expiring\n\nhidden concept",
        note_id="expiring",
        valid_until=NOW + timedelta(minutes=1),
        now=NOW,
    )
    index.rebuild(store)

    assert [hit.note_id for hit in service.search(request("meaning")).hits] == [
        "expiring"
    ]

    current[0] = NOW + timedelta(minutes=2)

    assert service.search(request("meaning")).hits == ()


def test_semantic_route_excludes_legacy_invalid_verification(
    tmp_path: Path,
) -> None:
    store = MemoryStore(
        ScopeWorkspace(tmp_path / "project"),
        MemoryScope.PROJECT,
        "project",
    )
    index = MemoryIndex(store.workspace)
    evidence_index = EvidenceIndex(store.workspace)
    store.create_note(
        "notes/legacy-invalid.md",
        "# Legacy\n\nhidden concept",
        note_id="legacy-invalid",
        now=NOW,
    )
    index.rebuild(store)
    connection = sqlite3.connect(store.workspace.db_path)
    try:
        connection.execute(
            "UPDATE records SET last_verified_at = ?, updated_at = ?, "
            "verified_content_hash = NULL WHERE id = ?",
            (
                NOW.isoformat(),
                (NOW + timedelta(minutes=1)).isoformat(),
                "legacy-invalid",
            ),
        )
        connection.commit()
    finally:
        connection.close()
    semantic = SemanticIndex(
        workspace=store.workspace,
        store=store,
        memory_index=index,
        evidence_index=evidence_index,
        provider=FakeEmbedder(),
    )
    service = RetrievalService(
        store,
        index,
        evidence_index,
        semantic_index=semantic,
        policy=RetrievalPolicy(enabled_routes=("semantic_memory",)),
    )

    assert service.search(request("meaning")).hits == ()


def test_store_listener_prebuilds_after_committed_note_is_indexed(
    tmp_path: Path,
) -> None:
    provider = FakeEmbedder()
    store = MemoryStore(
        ScopeWorkspace(tmp_path / "project"),
        MemoryScope.PROJECT,
        "project",
    )
    index = MemoryIndex(store.workspace)
    evidence_index = EvidenceIndex(store.workspace)
    store.add_write_listener(lambda: index.rebuild(store))
    semantic = SemanticIndex(
        workspace=store.workspace,
        store=store,
        memory_index=index,
        evidence_index=evidence_index,
        provider=provider,
    )
    service = RetrievalService(
        store,
        index,
        evidence_index,
        semantic_index=semantic,
    )

    store.create_note(
        "notes/committed.md",
        "# Committed\n\nhidden concept",
        note_id="committed",
        now=NOW,
    )

    deadline = time.monotonic() + 2
    while (
        semantic.prebuild_status().running or provider.calls == 0
    ) and time.monotonic() < deadline:
        time.sleep(0.01)

    assert semantic.prebuild_status().last_error == ""
    assert provider.calls == 1
    assert semantic.pending_count() == 0
    assert [hit.note_id for hit in service.search(request("meaning")).hits] == [
        "committed"
    ]


def test_semantic_provider_failure_keeps_lexical_results(tmp_path: Path) -> None:
    provider = FakeEmbedder(fail=True)
    store, index, _, _, service = make_service(tmp_path, provider=provider)
    store.create_note(
        "notes/needle.md",
        "# Needle\n\nneedle exact evidence",
        note_id="needle",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(request("needle"))

    assert [hit.note_id for hit in results.hits] == ["needle"]
    semantic_diagnostic = next(
        item
        for item in results.route_diagnostics
        if item.route == "semantic_memory"
    )
    assert semantic_diagnostic.status == "unavailable"
    assert service.semantic_index.pending_count() >= 1
    assert service.semantic_index.pending_hashes()
    assert service.semantic_index.pending_details()[0]["reason"]


def test_semantic_embedding_batches_use_bounded_concurrency(
    tmp_path: Path,
) -> None:
    provider = ConcurrentEmbedder()
    _, _, _, semantic, _ = make_service(
        tmp_path,
        provider=provider,
        batch_size=1,
        max_concurrency=3,
    )

    vectors = semantic._vectors_for_texts(
        tuple(f"text-{index}" for index in range(8)),
        deadline=time.monotonic() + 5,
        representation="document",
    )

    assert len(vectors) == 8
    assert provider.calls == 8
    assert 1 < provider.max_active <= 3


def test_embedding_provider_splits_batches_by_character_budget(
    monkeypatch,
) -> None:
    batches: list[tuple[str, ...]] = []

    def fake_embed_batch(
        self,
        texts,
        *,
        timeout_seconds,
    ):
        del timeout_seconds
        batches.append(texts)
        return tuple((1.0, 0.0, 0.0, 0.0) for _ in texts)

    monkeypatch.setattr(
        OpenAICompatEmbeddingProvider,
        "_embed_batch",
        fake_embed_batch,
    )
    provider = OpenAICompatEmbeddingProvider(
        model="fake",
        dimensions=4,
        base_url="https://example.invalid/v1",
        batch_size=10,
        max_batch_chars=5,
    )

    vectors = provider.embed(("aa", "bbb", "cccccc", "d"))

    assert len(vectors) == 4
    assert batches == [
        ("aa", "bbb"),
        ("cccccc",),
        ("d",),
    ]


def test_semantic_generation_change_reembeds_new_document_text(
    tmp_path: Path,
) -> None:
    provider = FakeEmbedder()
    store, index, _, _, service = make_service(tmp_path, provider=provider)
    store.create_note(
        "notes/changing.md",
        "# Changing\n\nhidden first version",
        note_id="changing",
        now=NOW,
    )
    index.rebuild(store)
    service.search(request("meaning"))

    store.update_note(
        "changing",
        "# Changing\n\nhidden second version",
        expected_revision=1,
        now=NOW,
    )
    index.rebuild(store)
    service.search(request("meaning"))

    assert provider.calls >= 2


def test_embedding_identity_change_does_not_reuse_vectors(
    tmp_path: Path,
) -> None:
    first_provider = FakeEmbedder(identity="fake-a:4")
    store, index, evidence, _, first_service = make_service(
        tmp_path,
        provider=first_provider,
    )
    store.create_note(
        "notes/identity.md",
        "# Identity\n\nhidden concept",
        note_id="identity",
        now=NOW,
    )
    index.rebuild(store)
    first_service.search(request("meaning"))

    second_provider = FakeEmbedder(identity="fake-b:4")
    second_semantic = SemanticIndex(
        workspace=store.workspace,
        store=store,
        memory_index=index,
        evidence_index=evidence,
        provider=second_provider,
    )
    second_service = RetrievalService(
        store,
        index,
        evidence,
        semantic_index=second_semantic,
    )
    second_service.search(request("meaning"))

    assert second_provider.calls == 2


def test_existing_vectors_remain_readable_across_index_instances(
    tmp_path: Path,
) -> None:
    first_provider = FakeEmbedder()
    store, index, evidence, _, first_service = make_service(
        tmp_path,
        provider=first_provider,
    )
    store.create_note(
        "notes/one.md",
        "# One\n\nhidden concept",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)
    first_service.search(request("meaning"))
    calls_after_first = first_provider.calls

    second_provider = FakeEmbedder()
    second_semantic = SemanticIndex(
        workspace=store.workspace,
        store=store,
        memory_index=index,
        evidence_index=evidence,
        provider=second_provider,
        prebuild_on_write=False,
    )
    second_service = RetrievalService(
        store,
        index,
        evidence,
        semantic_index=second_semantic,
    )
    results = second_service.search(request("meaning"))

    assert [hit.note_id for hit in results.hits] == ["one"]
    assert second_semantic.vector_generation("document") > 0
    assert second_provider.calls <= calls_after_first + 1


def test_schema_version_migration_bumps_semantic_epoch(
    tmp_path: Path,
) -> None:
    store, index, evidence, semantic, _ = make_service(tmp_path)
    before = semantic.generation_snapshot().epoch
    connection = sqlite3.connect(store.workspace.db_path)
    try:
        connection.execute(
            "UPDATE semantic_generations SET generation = 0 "
            "WHERE key = 'semantic:schema_version'"
        )
        connection.commit()
    finally:
        connection.close()

    migrated = SemanticIndex(
        workspace=store.workspace,
        store=store,
        memory_index=index,
        evidence_index=evidence,
        provider=FakeEmbedder(),
        prebuild_on_write=False,
    )

    assert migrated.generation_snapshot().epoch > before


def test_prebuild_coordinator_reruns_when_write_arrives_while_running() -> None:
    started = threading.Event()
    release = threading.Event()

    class SlowPrebuild:
        calls = 0

        def prebuild_documents(self):
            self.calls += 1
            if self.calls == 1:
                started.set()
                release.wait(2)

    index = SlowPrebuild()
    coordinator = SemanticPrebuildCoordinator(index)

    assert coordinator.schedule() is True
    assert started.wait(2)
    assert coordinator.schedule() is False
    release.set()

    deadline = time.monotonic() + 2
    while coordinator.status().running and time.monotonic() < deadline:
        time.sleep(0.01)
    assert index.calls == 2
    assert coordinator.status().last_error == ""


def test_semantic_and_lexical_routes_share_one_source_identity(
    tmp_path: Path,
) -> None:
    provider = FakeEmbedder()
    store, index, _, _, service = make_service(tmp_path, provider=provider)
    store.create_note(
        "notes/shared.md",
        "# Shared\n\nneedle hidden concept",
        note_id="shared",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(request("needle"))

    assert len(results.hits) == 1
    assert {route.route for route in results.hits[0].routes} == {
        "memory_fts",
        "semantic_memory",
    }


def test_semantic_route_can_be_enabled_without_lexical_route(
    tmp_path: Path,
) -> None:
    provider = FakeEmbedder()
    store, index, _, _, service = make_service(
        tmp_path,
        provider=provider,
        policy=RetrievalPolicy(enabled_routes=("semantic_memory",)),
    )
    store.create_note(
        "notes/semantic-only.md",
        "# Semantic\n\nhidden concept",
        note_id="semantic-only",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(request("meaning"))

    assert len(results.hits) == 1
    assert {route.route for route in results.hits[0].routes} == {
        "semantic_memory"
    }


def test_route_budget_limits_a_route_before_final_page(
    tmp_path: Path,
) -> None:
    store, index, _, _, service = make_service(
        tmp_path,
        provider=FakeEmbedder(fail=True),
        policy=RetrievalPolicy(
            route_budgets=(RouteBudget(route="memory_fts", limit=1),),
        ),
    )
    for name in ("a", "b", "c"):
        store.create_note(
            f"notes/{name}.md",
            f"# {name}\n\nshared value",
            note_id=name,
            now=NOW,
        )
    index.rebuild(store)

    results = service.search(request("shared"))

    assert len(results.hits) == 1


def test_rrf_uses_route_rank_not_raw_score(tmp_path: Path) -> None:
    _, _, _, _, service = make_service(tmp_path)
    first = SearchHit(
        domain=SearchDomain.EVIDENCE,
        source_id="session:s#event-0",
        session_id="s",
        event_index=0,
        excerpt="first",
        score=10_000.0,
        content_hash="a" * 64,
        routes=(RouteContribution("high-raw", 1, 10_000.0),),
    )
    second = SearchHit(
        domain=SearchDomain.EVIDENCE,
        source_id="session:s#event-1",
        session_id="s",
        event_index=1,
        excerpt="second",
        score=0.001,
        content_hash="b" * 64,
        routes=(RouteContribution("low-raw", 1, 0.001),),
    )

    fused = service._fuse_ranked_hits(
        ((first, second), (second,)),
    )

    assert fused[0].source_id == "session:s#event-1"


def test_semantic_path_filter_is_applied(tmp_path: Path) -> None:
    provider = FakeEmbedder()
    store, index, _, _, service = make_service(tmp_path, provider=provider)
    store.create_note(
        "notes/keep.md",
        "# Keep\n\nhidden keep",
        note_id="keep",
        now=NOW,
    )
    store.create_note(
        "notes/other.md",
        "# Other\n\nhidden other",
        note_id="other",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(
        SearchRequest(
            query="meaning",
            domain=SearchDomain.MEMORY,
            limit=5,
            excerpt_chars=200,
            path_prefix="notes/keep",
        )
    )

    assert [hit.note_id for hit in results.hits] == ["keep"]


def test_neighbor_candidates_are_separate_and_deduplicated(
    tmp_path: Path,
) -> None:
    store, _, evidence_index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(neighbor_limit=2, neighbor_distance=1),
    )
    for text in (
        "first neighbor",
        "middle needle",
        "third neighbor",
    ):
        store.append_evidence("session-one", text, now=NOW)
    evidence_index.rebuild()

    results = service.search(
        request("needle", SearchDomain.EVIDENCE)
    )

    assert results.hits[0].event_index == 1
    assert {hit.neighbor_of for hit in results.hits[1:]} == {
        results.hits[0].source_id
    }
    assert {hit.source_id for hit in results.hits[1:]} == {
        "session:session-one#event-0",
        "session:session-one#event-2",
    }


def test_memory_section_neighbors_are_separate_candidates(
    tmp_path: Path,
) -> None:
    store, index, _, _, service = make_service(
        tmp_path,
        provider=FakeEmbedder(fail=True),
        policy=RetrievalPolicy(neighbor_limit=1, neighbor_distance=1),
    )
    store.create_note(
        "notes/sections.md",
        "# Root\n\nalpha value\n\n## Next\n\nnext value",
        note_id="sections",
        now=NOW,
    )
    index.rebuild(store)

    results = service.search(request("alpha"))

    assert results.hits
    assert any(hit.neighbor_of is not None for hit in results.hits)


def test_semantic_element_followup_only_runs_inside_selected_event(
    tmp_path: Path,
) -> None:
    store, _, evidence_index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=("evidence_event_fts", "semantic_element"),
            semantic_element_limit=2,
        ),
    )
    store.append_evidence(
        "session-one",
        "RootWebArea 'Catalog'\n"
        "State: 0\n"
        "Accessibility tree:\n"
        "  main '', visible\n"
        "    button 'Ship', clickable, visible",
        kind="benchmark_trajectory",
        now=NOW,
    )
    evidence_index.rebuild()

    results = service.search(request("Ship", SearchDomain.EVIDENCE))

    assert results.hits
    assert results.hits[0].document_type == "element"
    assert results.hits[0].element_id
    assert "semantic_element" in {
        route.route for route in results.hits[0].routes
    }


def test_semantic_long_event_preserves_source_hash_and_recalls_later_chunk(
    tmp_path: Path,
) -> None:
    store, _, evidence_index, semantic, service = make_service(
        tmp_path,
        provider=FakeEmbedder(),
        max_chars_per_document=200,
    )
    content = (
        "Trajectory: long-event\n"
        "Goal: inspect a long accessibility event\n\n"
        + "\n".join("filler accessibility row" for _ in range(40))
        + "\nbutton 'hidden needle', clickable, visible"
    )
    ref = store.append_evidence(
        "session-long",
        content,
        kind="benchmark_trajectory",
        now=NOW,
    )
    evidence_index.rebuild()
    semantic.prebuild_documents(deadline=time.monotonic() + 5)

    results = service.search(request("meaning", SearchDomain.EVIDENCE))

    assert len(results.hits) == 1
    hit = results.hits[0]
    assert hit.source_id == ref.source_id
    assert hit.content_hash == ref.content_hash
    assert hit.content_start is not None
    assert hit.content_end is not None
    read = service.read_evidence(
        ref.session_id,
        ref.event_index,
        ref.content_hash,
        max_chars=500,
        content_start=hit.content_start,
        content_end=hit.content_end,
    )
    assert "hidden needle" in read.content


def test_global_element_fallback_is_disabled_when_coarse_parents_exist(
    tmp_path: Path,
) -> None:
    store, _, evidence_index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(
            enabled_routes=(
                "evidence_event_fts",
                "evidence_element_fts",
            ),
            element_followup_limit=1,
            semantic_element_limit=0,
        ),
    )
    for title in ("First", "Second"):
        store.append_evidence(
            "session-one",
            f"RootWebArea '{title}'\n"
            "State: 0\n"
            "Accessibility tree:\n"
            "  main '', visible\n"
            "    button 'Target', clickable, visible",
            kind="benchmark_trajectory",
            now=NOW,
        )
    evidence_index.rebuild()

    results = service.search(request("Target", SearchDomain.EVIDENCE))
    element_hits = [
        hit for hit in results.hits if hit.document_type == "element"
    ]

    assert element_hits
    assert {hit.event_index for hit in element_hits} == {0}


def test_session_grouping_orders_events_by_session_position(
    tmp_path: Path,
) -> None:
    store, _, evidence_index, _, service = make_service(
        tmp_path,
        policy=RetrievalPolicy(group_by_session=True),
    )
    for text in ("alpha first", "alpha second", "alpha third"):
        store.append_evidence("session-one", text, now=NOW)
    evidence_index.rebuild()

    results = service.search(request("alpha", SearchDomain.EVIDENCE))

    assert [hit.event_index for hit in results.hits] == [0, 1, 2]

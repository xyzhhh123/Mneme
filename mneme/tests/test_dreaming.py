import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from datetime import datetime, timezone
from pathlib import Path

import pytest

from mneme import (
    BootstrapBuilder,
    CandidateDraft,
    DreamingEngine,
    DreamOperation,
    DreamOperationKind,
    DreamPatch,
    DreamingScheduler,
    DreamingService,
    EvidenceIndex,
    EvidenceRef,
    InvalidRecordError,
    MemoryIndex,
    MemoryScope,
    MemoryState,
    MemoryStore,
    RetrievalService,
    ScopeWorkspace,
    SearchDomain,
    SearchRequest,
    build_candidate,
    observe_session,
)
from mneme.workspace_abi import MemoryWorkspaceABI
from mneme.storage.dream_snapshot import (
    begin_dream_transaction,
    capture_scope_snapshot,
)
from mneme.storage.locking import exclusive_lock

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)


def services(tmp_path: Path):
    workspace = ScopeWorkspace(tmp_path / "project")
    store = MemoryStore(workspace, MemoryScope.PROJECT, "project")
    index = MemoryIndex(workspace)
    evidence_index = EvidenceIndex(workspace)
    return store, index, evidence_index


def create_evidence_note(
    store: MemoryStore,
    path: str,
    content: str,
    *,
    note_id: str,
):
    evidence = store.append_evidence(
        f"dream-evidence-{note_id}",
        f"Evidence for {note_id}",
        now=NOW,
    )
    return store.create_note(
        path,
        content,
        note_id=note_id,
        evidence_refs=(evidence,),
        now=NOW,
    )


def test_stage_a_observes_session_and_fills_evidence(tmp_path: Path) -> None:
    store, _, evidence_index = services(tmp_path)
    store.append_evidence("session-one", "Use pnpm.", kind="turn", now=NOW)
    store.append_evidence(
        "session-one",
        "Tests passed.",
        kind="turn",
        now=NOW,
    )
    evidence_index.rebuild()

    observation = observe_session(evidence_index, "session-one")
    assert len(observation.events) == 2
    assert "Use pnpm." in observation.transcript

    async def generate(_observation):
        return CandidateDraft(
            path="notes/package-manager.md",
            content="# Package Manager\n\nUse pnpm.",
            evidence_refs=(),
        )

    candidate = asyncio.run(build_candidate(observation, generate))
    assert candidate.evidence_refs == observation.evidence_refs


def test_stage_a_rejects_cross_session_evidence(tmp_path: Path) -> None:
    store, _, evidence_index = services(tmp_path)
    store.append_evidence("session-one", "one", now=NOW)
    evidence_index.rebuild()
    observation = observe_session(evidence_index, "session-one")

    async def generate(_observation):
        return CandidateDraft(
            path="notes/wrong.md",
            content="# Wrong",
            evidence_refs=(
                EvidenceRef(
                    source_id="session:other#event-0",
                    session_id="other",
                    event_index=0,
                    content_hash="0" * 64,
                ),
            ),
        )

    with pytest.raises(InvalidRecordError, match="outside"):
        asyncio.run(build_candidate(observation, generate))


def test_stage_b_applies_patch_and_writes_receipt(tmp_path: Path) -> None:
    store, index, _ = services(tmp_path)
    evidence = store.append_evidence("session-one", "Use pnpm.", now=NOW)
    patch = DreamPatch(
        base_generation=store.generation().generation,
        operations=(
            DreamOperation(
                kind=DreamOperationKind.CREATE,
                note_id="package-manager",
                path="notes/package-manager.md",
                content="# Package Manager\n\nUse pnpm.",
                evidence_refs=(evidence,),
            ),
            DreamOperation(
                kind=DreamOperationKind.UPDATE,
                note_id="package-manager",
                content="# Package Manager\n\nUse pnpm 10.",
                expected_revision=1,
                evidence_refs=(evidence,),
            ),
        ),
    )

    result = DreamingEngine(store, index).apply(patch)

    assert result.generation_after > result.generation_before
    assert store.read_note("package-manager").endswith("Use pnpm 10.")
    receipt = json.loads(
        (store.workspace.dream_jobs_dir / f"{result.job_id}.json").read_text(
            encoding="utf-8"
        )
    )
    assert receipt["status"] == "applied"
    assert not (
        store.workspace.dream_jobs_dir / result.job_id / "snapshot"
    ).exists()


def test_dreaming_patch_is_atomically_visible_to_readers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, index, evidence_index = services(tmp_path)
    retrieval = RetrievalService(store, index, evidence_index)
    bootstrap = BootstrapBuilder(store, index)
    workspace_abi = MemoryWorkspaceABI(store, index)
    store.create_note(
        "notes/state.md",
        "# State\n\natomicneedle old",
        note_id="state",
        now=NOW,
    )
    index.rebuild(store)
    patch = DreamPatch(
        base_generation=store.generation().generation,
        operations=(
            DreamOperation(
                kind=DreamOperationKind.UPDATE,
                note_id="state",
                content="# State\n\natomicneedle new",
                expected_revision=1,
            ),
        ),
    )
    engine = DreamingEngine(store, index)
    original_apply_operation = engine._apply_operation
    operation_applied = threading.Event()
    release_patch = threading.Event()

    def blocked_apply_operation(operation):
        record = original_apply_operation(operation)
        operation_applied.set()
        if not release_patch.wait(timeout=5):
            raise RuntimeError("test did not release the Dreaming patch")
        return record

    monkeypatch.setattr(engine, "_apply_operation", blocked_apply_operation)
    readers = {
        "search": lambda: retrieval.search(
            SearchRequest(
                query="atomicneedle",
                domain=SearchDomain.MEMORY,
                limit=5,
                excerpt_chars=120,
            )
        ),
        "store": lambda: store.read_note("state"),
        "bootstrap": lambda: bootstrap.build(token_budget=200),
        "workspace": lambda: workspace_abi.read("notes/state.md"),
    }
    reader_started = {name: threading.Event() for name in readers}

    def run_reader(name: str):
        reader_started[name].set()
        return readers[name]()

    with ThreadPoolExecutor(max_workers=5) as executor:
        patch_future = executor.submit(engine.apply, patch)
        assert operation_applied.wait(timeout=5)
        read_futures = {
            name: executor.submit(run_reader, name) for name in readers
        }
        assert all(event.wait(timeout=1) for event in reader_started.values())
        try:
            for future in read_futures.values():
                with pytest.raises(FutureTimeoutError):
                    future.result(timeout=0.05)
        finally:
            release_patch.set()

        patch_future.result(timeout=5)
        search_results = read_futures["search"].result(timeout=5)
        store_content = read_futures["store"].result(timeout=5)
        bootstrap_context = read_futures["bootstrap"].result(timeout=5)
        workspace_content = read_futures["workspace"].result(timeout=5)

    assert len(search_results.hits) == 1
    assert "new" in search_results.hits[0].excerpt
    assert "old" not in search_results.hits[0].excerpt
    assert store_content.endswith("new")
    assert workspace_content.endswith("new")
    assert bootstrap_context.memory_generation >= 2


def test_stage_b_rejects_stale_generation(tmp_path: Path) -> None:
    store, index, _ = services(tmp_path)
    patch = DreamPatch(
        base_generation=99,
        operations=(
            DreamOperation(
                kind=DreamOperationKind.CREATE,
                path="notes/one.md",
                content="# One",
            ),
        ),
    )

    with pytest.raises(InvalidRecordError, match="generation"):
        DreamingEngine(store, index).apply(patch)


def test_stage_b_rolls_back_created_note_on_later_failure(tmp_path: Path) -> None:
    store, index, _ = services(tmp_path)
    store.create_note("notes/existing.md", "# Existing", note_id="existing", now=NOW)
    index.rebuild(store)
    memory_index_before = store.workspace.memory_index_path.read_text(encoding="utf-8")
    patch = DreamPatch(
        base_generation=store.generation().generation,
        operations=(
            DreamOperation(
                kind=DreamOperationKind.CREATE,
                note_id="created",
                path="notes/created.md",
                content="# Created",
            ),
            DreamOperation(
                kind=DreamOperationKind.UPDATE,
                note_id="missing",
                content="# Missing",
                expected_revision=1,
            ),
        ),
    )

    with pytest.raises(Exception):
        DreamingEngine(store, index).apply(patch)

    assert store.get("created") is None
    assert (
        store.workspace.memory_index_path.read_text(encoding="utf-8")
        == memory_index_before
    )


def test_interrupted_dreaming_patch_recovers_on_next_scope_access(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, index, _ = services(tmp_path)
    store.create_note(
        "notes/state.md",
        "# State\n\nbefore crash",
        note_id="state",
        now=NOW,
    )
    index.rebuild(store)
    patch = DreamPatch(
        base_generation=store.generation().generation,
        operations=(
            DreamOperation(
                kind=DreamOperationKind.UPDATE,
                note_id="state",
                content="# State\n\nafter crash",
                expected_revision=1,
            ),
        ),
    )
    engine = DreamingEngine(store, index)
    original_apply_operation = engine._apply_operation

    def interrupt_after_mutation(operation):
        original_apply_operation(operation)
        raise KeyboardInterrupt

    monkeypatch.setattr(engine, "_apply_operation", interrupt_after_mutation)

    with pytest.raises(KeyboardInterrupt):
        engine.apply(patch)

    assert store.read_note("state").endswith("before crash")
    record = store.get("state")
    assert record is not None
    assert record.revision == 1
    receipts = list(store.workspace.dream_jobs_dir.glob("*.json"))
    assert len(receipts) == 1
    assert json.loads(receipts[0].read_text(encoding="utf-8"))["status"] == "recovered"
    assert not (receipts[0].parent / receipts[0].stem / "snapshot").exists()


def test_recovery_keeps_an_applied_patch_when_marker_remains(tmp_path: Path) -> None:
    store, index, _ = services(tmp_path)
    store.create_note(
        "notes/state.md",
        "# State\n\nbefore commit",
        note_id="state",
        now=NOW,
    )
    index.rebuild(store)
    job_id = "committed-job"
    snapshot = store.workspace.dream_jobs_dir / job_id / "snapshot"
    receipt = store.workspace.dream_jobs_dir / f"{job_id}.json"

    with exclusive_lock(store.workspace.lock_path):
        capture_scope_snapshot(store.workspace, snapshot)
        begin_dream_transaction(
            store.workspace,
            job_id=job_id,
            snapshot=snapshot,
        )
        store.update_note(
            "state",
            "# State\n\nafter commit",
            expected_revision=1,
            now=NOW,
        )
        receipt.write_text(
            json.dumps({"status": "applied"}) + "\n",
            encoding="utf-8",
        )

    assert store.read_note("state").endswith("after commit")
    assert json.loads(receipt.read_text(encoding="utf-8"))["status"] == "applied"
    assert not snapshot.exists()


def test_stage_b_deletes_softly_as_last_operation(tmp_path: Path) -> None:
    store, index, _ = services(tmp_path)
    create_evidence_note(store, "notes/one.md", "# One", note_id="one")
    patch = DreamPatch(
        base_generation=store.generation().generation,
        operations=(
            DreamOperation(
                kind=DreamOperationKind.DELETE,
                note_id="one",
                expected_revision=1,
                reason="obsolete",
            ),
        ),
    )

    DreamingEngine(store, index).apply(patch)

    record = store.get("one")
    assert record is not None
    assert record.state is MemoryState.DELETED


def test_stage_b_renames_and_restores_notes(tmp_path: Path) -> None:
    store, index, _ = services(tmp_path)
    create_evidence_note(store, "notes/old.md", "# Old", note_id="one")
    patch = DreamPatch(
        base_generation=store.generation().generation,
        operations=(
            DreamOperation(
                kind=DreamOperationKind.RENAME,
                note_id="one",
                new_path="notes/new.md",
                expected_revision=1,
            ),
            DreamOperation(
                kind=DreamOperationKind.ARCHIVE,
                note_id="one",
                expected_revision=2,
                reason="old",
            ),
            DreamOperation(
                kind=DreamOperationKind.RESTORE,
                note_id="one",
                expected_revision=3,
                reason="useful again",
            ),
        ),
    )

    DreamingEngine(store, index).apply(patch)

    record = store.get("one")
    assert record is not None
    assert record.path == "notes/new.md"
    assert record.state is MemoryState.ACTIVE
    assert record.revision == 4


def test_stage_b_supersedes_and_restores_note(tmp_path: Path) -> None:
    store, index, _ = services(tmp_path)
    create_evidence_note(store, "notes/old.md", "# Old", note_id="old")
    store.create_note("notes/new.md", "# New", note_id="new", now=NOW)
    patch = DreamPatch(
        base_generation=store.generation().generation,
        operations=(
            DreamOperation(
                kind=DreamOperationKind.SUPERSEDE,
                note_id="old",
                superseded_by="new",
                expected_revision=1,
            ),
            DreamOperation(
                kind=DreamOperationKind.RESTORE,
                note_id="old",
                expected_revision=2,
                reason="successor rejected",
            ),
        ),
    )

    DreamingEngine(store, index).apply(patch)

    record = store.get("old")
    assert record is not None
    assert record.state is MemoryState.ACTIVE
    assert record.superseded_by is None


def test_dreaming_service_runs_provider_candidate_to_patch(tmp_path: Path) -> None:
    store, index, evidence_index = services(tmp_path)
    store.append_evidence("session-one", "Use pnpm.", now=NOW)
    evidence_index.rebuild()
    service = DreamingService(
        evidence_index,
        DreamingEngine(store, index),
    )

    async def generate(_observation):
        return CandidateDraft(
            note_id="package-manager",
            path="notes/package-manager.md",
            content="# Package Manager\n\nUse pnpm.",
            evidence_refs=(),
        )

    first = asyncio.run(service.dream_session("session-one", generate))
    record = store.get("package-manager")
    assert record is not None
    assert record.revision == 1
    assert record.evidence_refs
    assert first.generation_after > first.generation_before

    async def update(_observation):
        return CandidateDraft(
            note_id="package-manager",
            path="notes/package-manager.md",
            content="# Package Manager\n\nUse pnpm 10.",
            evidence_refs=(),
        )

    asyncio.run(service.dream_session("session-one", update))
    updated = store.get("package-manager")
    assert updated is not None
    assert updated.revision == 2
    assert store.read_note("package-manager").endswith("Use pnpm 10.")


def test_candidate_with_duplicate_content_updates_existing_note(tmp_path: Path) -> None:
    store, index, evidence_index = services(tmp_path)
    evidence = store.append_evidence("session-one", "Use pnpm.", now=NOW)
    store.create_note(
        "notes/package-manager.md",
        "# Package Manager\n\nUse pnpm.",
        note_id="package-manager",
        evidence_refs=(evidence,),
        now=NOW,
    )
    evidence_index.rebuild()
    service = DreamingService(
        evidence_index,
        DreamingEngine(store, index),
    )

    async def duplicate(_observation):
        return CandidateDraft(
            note_id="different-id",
            path="notes/different.md",
            content="# Package Manager\n\nUse pnpm.",
            evidence_refs=(),
        )

    asyncio.run(service.dream_session("session-one", duplicate))

    assert store.get("different-id") is None
    record = store.get("package-manager")
    assert record is not None
    assert record.revision == 2
    assert record.evidence_refs == (evidence,)


def test_scheduler_enqueues_and_completes_session(tmp_path: Path) -> None:
    store, index, evidence_index = services(tmp_path)
    store.append_evidence("session-one", "Use pnpm.", now=NOW)
    evidence_index.rebuild()
    scheduler = DreamingScheduler(store, evidence_index)
    service = DreamingService(evidence_index, DreamingEngine(store, index))

    assert scheduler.enqueue_pending_sessions() == 1

    async def generate(_observation):
        return CandidateDraft(
            note_id="package-manager",
            path="notes/package-manager.md",
            content="# Package Manager\n\nUse pnpm.",
            evidence_refs=(),
        )

    result = asyncio.run(
        scheduler.run_once(
            service,
            generate,
            lease_seconds=30,
            timeout_seconds=10,
            max_attempts=2,
            repair_delay_seconds=0,
        )
    )

    assert result.status == "completed"
    assert scheduler.jobs(status="completed")[0]["session_id"] == "session-one"
    assert scheduler.enqueue_pending_sessions() == 0


def test_scheduler_repair_queue_and_lease_exclusion(tmp_path: Path) -> None:
    store, index, evidence_index = services(tmp_path)
    store.append_evidence("session-one", "Use pnpm.", now=NOW)
    evidence_index.rebuild()
    scheduler = DreamingScheduler(store, evidence_index)
    scheduler.enqueue_pending_sessions()
    service = DreamingService(evidence_index, DreamingEngine(store, index))

    claimed = scheduler.claim_next(owner="first", lease_seconds=30)
    assert claimed is not None
    assert scheduler.claim_next(owner="second", lease_seconds=30) is None
    scheduler._release_lease("first")

    async def fail(_observation):
        raise RuntimeError("provider unavailable")

    result = asyncio.run(
        scheduler.run_once(
            service,
            fail,
            lease_seconds=30,
            timeout_seconds=10,
            max_attempts=3,
            repair_delay_seconds=60,
        )
    )

    assert result.status == "repair"
    job = scheduler.jobs(status="repair")[0]
    assert job["last_error"] == "provider unavailable"
    assert job["next_attempt_at"] > job["updated_at"]


def test_scheduler_drain_due_processes_a_bounded_batch(tmp_path: Path) -> None:
    store, index, evidence_index = services(tmp_path)
    store.append_evidence("session-one", "One.", now=NOW)
    store.append_evidence("session-two", "Two.", now=NOW)
    evidence_index.rebuild()
    scheduler = DreamingScheduler(store, evidence_index)
    service = DreamingService(evidence_index, DreamingEngine(store, index))

    async def generate(observation):
        return CandidateDraft(
            note_id=observation.session_id,
            path=f"notes/{observation.session_id}.md",
            content=f"# {observation.session_id}",
            evidence_refs=(),
        )

    result = asyncio.run(
        scheduler.drain_due(
            service,
            generate,
            max_jobs=1,
            lease_seconds=30,
            timeout_seconds=10,
            max_attempts=2,
            repair_delay_seconds=0,
        )
    )

    assert result.queued == 2
    assert len(result.runs) == 1
    assert result.runs[0].status == "completed"


def test_scheduler_drain_due_runs_and_persists_scope_consolidation(
    tmp_path: Path,
) -> None:
    store, index, evidence_index = services(tmp_path)
    for note_id, body in (
        ("duplicate-a", "same body"),
        ("duplicate-b", "same body"),
    ):
        evidence = store.append_evidence(
            f"scope-{note_id}",
            f"Evidence for {note_id}",
            now=NOW,
        )
        store.create_note(
            f"notes/{note_id}.md",
            f"# Merge\n\n{body}",
            note_id=note_id,
            evidence_refs=(evidence,),
            now=NOW,
        )
    for note_id, body in (
        ("conflict-a", "use pnpm"),
        ("conflict-b", "use npm"),
    ):
        evidence = store.append_evidence(
            f"scope-{note_id}",
            f"Evidence for {note_id}",
            now=NOW,
        )
        store.create_note(
            f"notes/{note_id}.md",
            f"# Conflict\n\n{body}",
            note_id=note_id,
            evidence_refs=(evidence,),
            now=NOW,
        )
    index.rebuild(store)
    scheduler = DreamingScheduler(store, evidence_index)
    service = DreamingService(evidence_index, DreamingEngine(store, index))

    async def generate(_observation):
        raise AssertionError("session generator should not be called")

    result = asyncio.run(
        scheduler.drain_due(
            service,
            generate,
            max_jobs=1,
            lease_seconds=30,
            timeout_seconds=10,
            max_attempts=2,
            repair_delay_seconds=0,
        )
    )

    assert result.scope is not None
    assert len(result.scope.applied) == 1
    assert len(result.scope.conflicts) == 1
    state = scheduler.scope_state()
    assert len(state["conflicts"]) == 1
    assert state["last_error"] == ""


def test_scope_consolidation_respects_scope_lease(tmp_path: Path) -> None:
    store, index, evidence_index = services(tmp_path)
    for note_id in ("duplicate-a", "duplicate-b"):
        evidence = store.append_evidence(
            f"scope-lease-{note_id}",
            f"Evidence for {note_id}",
            now=NOW,
        )
        store.create_note(
            f"notes/{note_id}.md",
            "# Shared\n\nsame body",
            note_id=note_id,
            evidence_refs=(evidence,),
            now=NOW,
        )
    index.rebuild(store)
    first = DreamingScheduler(store, evidence_index)
    second = DreamingScheduler(store, evidence_index)
    service = DreamingService(evidence_index, DreamingEngine(store, index))
    assert first._claim_scope_lease("owner-one", lease_seconds=30)

    async def generate(_observation):
        raise AssertionError("session generator should not be called")

    result = asyncio.run(
        second.drain_due(
            service,
            generate,
            max_jobs=1,
            lease_seconds=30,
            timeout_seconds=10,
            max_attempts=2,
            repair_delay_seconds=0,
        )
    )

    assert result.scope_skipped is True
    assert result.scope is None
    assert store.get("duplicate-a").state is MemoryState.ACTIVE
    assert store.get("duplicate-b").state is MemoryState.ACTIVE

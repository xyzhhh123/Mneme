import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mneme import (
    BootstrapBuilder,
    EvidenceIndex,
    GenerationConflict,
    InvalidRecordError,
    MemoryIndex,
    MemoryRepresentation,
    MemoryScope,
    MemoryState,
    MemoryStore,
    RecordNotFound,
    RetrievalService,
    ScopeWorkspace,
    SearchDomain,
    SearchRequest,
    UsageStore,
)

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=1)


def services(tmp_path: Path, clock=None):
    workspace = ScopeWorkspace(tmp_path / "project")
    store = MemoryStore(workspace, MemoryScope.PROJECT, "project")
    index = MemoryIndex(workspace)
    evidence = EvidenceIndex(workspace)
    usage = UsageStore(workspace)
    retrieval = RetrievalService(
        store,
        index,
        evidence,
        clock=clock,
    )
    return store, index, evidence, usage, retrieval


def search(query: str) -> SearchRequest:
    return SearchRequest(
        query=query,
        domain=SearchDomain.MEMORY,
        limit=10,
        excerpt_chars=200,
    )


def test_representation_kind_is_derived_and_exposed_in_index_and_search(
    tmp_path: Path,
) -> None:
    store, index, _, _, retrieval = services(tmp_path)
    paths = {
        "notes/note.md": MemoryRepresentation.NOTE,
        "topics/topic.md": MemoryRepresentation.TOPIC,
        "wiki/wiki.md": MemoryRepresentation.WIKI,
        "playbooks/playbook.md": MemoryRepresentation.PLAYBOOK,
        "inbox/inbox.md": MemoryRepresentation.INBOX,
    }
    for note_id, path in enumerate(paths, 1):
        store.create_note(
            path,
            "# Shared\n\nrepresentation needle",
            note_id=f"note-{note_id}",
            now=NOW,
        )
    index.rebuild(store)

    assert {
        record.path: record.representation
        for record in store.list_records(states=(MemoryState.ACTIVE,))
    } == paths
    assert {
        unit.path: unit.representation for unit in index.units()
    } == {
        path: representation.value
        for path, representation in paths.items()
    }
    hits = retrieval.search(search("representation")).hits
    assert {
        hit.path: hit.representation for hit in hits
    } == {
        path: representation.value
        for path, representation in paths.items()
    }


def test_expired_record_is_hidden_from_search_read_and_bootstrap(
    tmp_path: Path,
) -> None:
    current = [NOW]
    store, index, _, _, retrieval = services(
        tmp_path,
        clock=lambda: current[0],
    )
    store.create_note(
        "notes/expiring.md",
        "# Expiring\n\nexpiring needle",
        note_id="expiring",
        valid_until=LATER,
        now=NOW,
    )
    index.rebuild(store)
    builder = BootstrapBuilder(store, index, clock=lambda: current[0])

    assert retrieval.search(search("needle")).hits
    assert "notes/expiring.md" in builder.build(token_budget=400).text

    current[0] = LATER + timedelta(seconds=1)

    assert retrieval.search(search("needle")).hits == ()
    with pytest.raises(RecordNotFound):
        retrieval.read_memory(
            "expiring",
            line_start=1,
            line_end=3,
            max_chars=200,
        )
    assert "notes/expiring.md" not in builder.build(token_budget=400).text


def test_set_valid_until_controls_default_visibility(tmp_path: Path) -> None:
    current = [NOW]
    store, index, _, _, retrieval = services(
        tmp_path,
        clock=lambda: current[0],
    )
    store.create_note(
        "notes/deadline.md",
        "# Deadline\n\ndeadline needle",
        note_id="deadline",
        now=NOW,
    )
    index.rebuild(store)

    store.set_valid_until(
        "deadline",
        LATER,
        expected_revision=1,
        now=NOW,
    )

    assert retrieval.search(search("needle")).hits
    current[0] = LATER + timedelta(seconds=1)
    assert retrieval.search(search("needle")).hits == ()


def test_legacy_invalid_verification_stays_hidden_from_search(
    tmp_path: Path,
) -> None:
    store, index, _, _, retrieval = services(tmp_path)
    store.create_note(
        "notes/legacy-verification.md",
        "# Legacy\n\nlegacy needle",
        note_id="legacy-verification",
        now=NOW,
    )
    index.rebuild(store)
    connection = sqlite3.connect(store.workspace.db_path)
    try:
        connection.execute(
            "UPDATE records SET last_verified_at = ?, updated_at = ?, "
            "verified_content_hash = NULL WHERE id = ?",
            (NOW.isoformat(), LATER.isoformat(), "legacy-verification"),
        )
        connection.commit()
    finally:
        connection.close()

    assert retrieval.search(search("needle")).hits == ()


def test_lagging_index_cannot_expose_stale_or_superseded_records(
    tmp_path: Path,
) -> None:
    store, index, _, _, retrieval = services(tmp_path)
    evidence = store.append_evidence(
        "governance-visibility",
        "Visibility lifecycle evidence",
        now=NOW,
    )
    store.create_note(
        "notes/stale.md",
        "# Stale\n\nstale needle",
        note_id="stale",
        evidence_refs=(evidence,),
        now=NOW,
    )
    store.create_note(
        "notes/old.md",
        "# Old\n\nold needle",
        note_id="old",
        evidence_refs=(evidence,),
        now=NOW,
    )
    store.create_note(
        "notes/successor.md",
        "# Successor\n\nfresh content",
        note_id="successor",
        evidence_refs=(evidence,),
        now=NOW,
    )
    index.rebuild(store)

    store.transition_state(
        "stale",
        MemoryState.STALE,
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test-suite",
        reason="stale visibility",
        now=LATER,
    )
    store.supersede_note(
        "old",
        "successor",
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test-suite",
        reason="replaced",
        now=LATER,
    )

    assert retrieval.search(search("needle")).hits == ()


def test_canonical_verification_becomes_stale_after_content_update(
    tmp_path: Path,
) -> None:
    current = [NOW]
    store, index, _, usage, retrieval = services(
        tmp_path,
        clock=lambda: current[0],
    )
    store.create_note(
        "notes/verified.md",
        "# Verified\n\nverified needle",
        note_id="verified",
        now=NOW,
    )
    index.rebuild(store)

    verified = store.verify_note(
        "verified",
        expected_revision=1,
        now=LATER,
    )

    assert verified.last_verified_at == LATER
    assert not hasattr(usage.get("verified"), "last_verified_at")

    current[0] = LATER + timedelta(seconds=1)
    assert retrieval.search(search("needle")).hits

    updated = store.update_note(
        "verified",
        "# Verified\n\nverified needle updated",
        expected_revision=1,
        now=LATER + timedelta(minutes=1),
    )
    index.rebuild_note(store, "verified")

    assert updated.last_verified_at == LATER
    current[0] = LATER + timedelta(minutes=2)
    assert retrieval.search(search("needle")).hits == ()
    builder = BootstrapBuilder(store, index, clock=lambda: current[0])
    assert "notes/verified.md" not in builder.build(token_budget=400).text


def test_verified_content_survives_metadata_and_lifecycle_changes(
    tmp_path: Path,
) -> None:
    current = [NOW]
    store, index, _, _, retrieval = services(
        tmp_path,
        clock=lambda: current[0],
    )
    evidence = store.append_evidence(
        "governance-metadata",
        "Metadata lifecycle evidence",
        now=NOW,
    )
    store.create_note(
        "notes/stable.md",
        "# Stable\n\nstable needle",
        note_id="stable",
        evidence_refs=(evidence,),
        now=NOW,
    )
    index.rebuild(store)
    store.verify_note(
        "stable",
        expected_revision=1,
        now=LATER,
    )

    renamed = store.rename_note(
        "stable",
        "topics/stable.md",
        expected_revision=1,
        now=LATER + timedelta(minutes=1),
    )
    index.rebuild_note(store, "stable")
    current[0] = LATER + timedelta(minutes=2)
    assert renamed.verified_content_hash == renamed.content_hash
    assert retrieval.search(search("needle")).hits

    renewed = store.set_valid_until(
        "stable",
        NOW + timedelta(days=30),
        expected_revision=2,
        now=LATER + timedelta(minutes=2),
    )
    index.rebuild_note(store, "stable")
    current[0] = LATER + timedelta(minutes=3)
    assert renewed.verified_content_hash == renewed.content_hash
    assert retrieval.search(search("needle")).hits

    archived = store.transition_state(
        "stable",
        MemoryState.ARCHIVED,
        expected_revision=renewed.revision,
        expected_generation=store.generation().generation,
        actor="test-suite",
        reason="metadata restore test",
        now=LATER + timedelta(minutes=3),
    )
    restored = store.transition_state(
        "stable",
        MemoryState.ACTIVE,
        expected_revision=archived.revision,
        now=LATER + timedelta(minutes=4),
    )
    index.rebuild_note(store, "stable")
    current[0] = LATER + timedelta(minutes=5)

    assert restored.verified_content_hash == restored.content_hash
    assert retrieval.search(search("needle")).hits


def test_destructive_transition_requires_audit_and_persists_after_hard_delete(
    tmp_path: Path,
) -> None:
    store, _, _, _, _ = services(tmp_path)
    original = store.append_evidence(
        "governance-original",
        "Original lifecycle evidence",
        now=NOW,
    )
    added = store.append_evidence(
        "governance-added",
        "Additional destructive-action evidence",
        now=NOW,
    )
    store.create_note(
        "notes/governed.md",
        "# Governed\n\nbody",
        note_id="governed",
        evidence_refs=(original,),
        now=NOW,
    )

    archived = store.transition_state(
        "governed",
        MemoryState.ARCHIVED,
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test-suite",
        reason="archive for audit test",
        evidence_refs=(added,),
        now=LATER,
    )

    assert {ref.source_id for ref in archived.evidence_refs} == {
        original.source_id,
        added.source_id,
    }
    first_event = store.lifecycle_events("governed")[0]
    assert first_event["actor"] == "test-suite"
    assert first_event["reason"] == "archive for audit test"
    assert first_event["from_state"] == "active"
    assert first_event["to_state"] == "archived"
    assert first_event["expected_generation"] == 3
    assert first_event["resulting_generation"] == 4
    assert set(first_event["evidence"]) == {
        original.source_id,
        added.source_id,
    }

    restored = store.transition_state(
        "governed",
        MemoryState.ACTIVE,
        expected_revision=2,
        now=LATER + timedelta(minutes=1),
    )
    assert restored.state is MemoryState.ACTIVE

    store.delete_note(
        "governed",
        expected_revision=3,
        expected_generation=store.generation().generation,
        actor="test-suite",
        hard=True,
        reason="hard delete for audit test",
        now=LATER + timedelta(minutes=2),
    )

    assert store.get("governed") is None
    events = store.lifecycle_events("governed")
    assert len(events) == 2
    assert events[-1]["to_state"] == "deleted"
    assert events[-1]["actor"] == "test-suite"


def test_destructive_transition_rejects_missing_or_stale_context(
    tmp_path: Path,
) -> None:
    store, _, _, _, _ = services(tmp_path)
    evidence = store.append_evidence(
        "governance-check",
        "Lifecycle check evidence",
        now=NOW,
    )
    store.create_note(
        "notes/check.md",
        "# Check\n\nbody",
        note_id="check",
        evidence_refs=(evidence,),
        now=NOW,
    )
    generation = store.generation().generation

    with pytest.raises(InvalidRecordError, match="expected_generation"):
        store.transition_state(
            "check",
            MemoryState.STALE,
            expected_revision=1,
            actor="test",
            reason="missing generation",
            now=LATER,
        )
    with pytest.raises(GenerationConflict):
        store.transition_state(
            "check",
            MemoryState.STALE,
            expected_revision=1,
            expected_generation=generation - 1,
            actor="test",
            reason="stale generation",
            now=LATER,
        )
    with pytest.raises(InvalidRecordError, match="actor"):
        store.transition_state(
            "check",
            MemoryState.STALE,
            expected_revision=1,
            expected_generation=generation,
            reason="missing actor",
            now=LATER,
        )
    with pytest.raises(InvalidRecordError, match="reason"):
        store.transition_state(
            "check",
            MemoryState.STALE,
            expected_revision=1,
            expected_generation=generation,
            actor="test",
            now=LATER,
        )

    store.create_note(
        "notes/no-evidence.md",
        "# No Evidence\n\nbody",
        note_id="no-evidence",
        now=LATER,
    )
    with pytest.raises(InvalidRecordError, match="evidence"):
        store.transition_state(
            "no-evidence",
            MemoryState.STALE,
            expected_revision=1,
            expected_generation=store.generation().generation,
            actor="test",
            reason="missing evidence",
            now=LATER + timedelta(minutes=1),
        )

import threading
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mneme import (
    ContentHashMismatch,
    InvalidRecordError,
    MemoryStore,
    MemoryScope,
    MemoryState,
    RecordNotFound,
    RevisionConflict,
    ScopeWorkspace,
    is_default_visible,
)
from mneme.storage.locking import exclusive_lock
from mneme.storage.hashing import sha256_text

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=1)


def make_store(home: Path) -> MemoryStore:
    return MemoryStore(
        ScopeWorkspace(home / "project-one"),
        MemoryScope.PROJECT,
        "project-one",
    )


def evidence_for(store: MemoryStore, name: str):
    return store.append_evidence(
        f"evidence-{name}",
        f"Evidence supporting lifecycle action for {name}",
        kind="memory_lifecycle",
        now=NOW,
    )


def test_create_read_and_restart(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    created = store.create_note(
        "notes/one.md",
        "# One\n",
        note_id="note-one",
        now=NOW,
    )

    assert created.scope_id == "project-one"
    assert created.state is MemoryState.ACTIVE
    assert store.read_note("note-one") == "# One\n"

    reopened = make_store(tmp_path)
    assert reopened.get("note-one") == created
    assert reopened.read_revision("note-one", 1) == "# One\n"
    assert reopened.generation().generation == 1


def test_schema_migration_backfills_verified_content_hash(
    tmp_path: Path,
) -> None:
    workspace = ScopeWorkspace(tmp_path / "legacy")
    workspace.prepare()
    content_hash = sha256_text("legacy")
    connection = sqlite3.connect(workspace.db_path)
    try:
        connection.execute(
            "CREATE TABLE records ("
            "id TEXT PRIMARY KEY, scope TEXT NOT NULL, scope_id TEXT NOT NULL, "
            "state TEXT NOT NULL, path TEXT NOT NULL, revision INTEGER NOT NULL, "
            "content_hash TEXT NOT NULL, created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, valid_until TEXT, "
            "last_verified_at TEXT, superseded_by TEXT)"
        )
        connection.execute(
            "INSERT INTO records VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "legacy",
                "project",
                "legacy",
                "active",
                "notes/legacy.md",
                1,
                content_hash,
                NOW.isoformat(),
                NOW.isoformat(),
                None,
                NOW.isoformat(),
                None,
            ),
        )
        connection.execute(
            "INSERT INTO records VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "stale-verification",
                "project",
                "legacy",
                "active",
                "notes/stale-verification.md",
                1,
                content_hash,
                NOW.isoformat(),
                LATER.isoformat(),
                None,
                NOW.isoformat(),
                None,
            ),
        )
        connection.commit()
    finally:
        connection.close()

    store = MemoryStore(workspace, MemoryScope.PROJECT, "legacy")
    record = store.get("legacy")
    stale = store.get("stale-verification")

    assert record is not None
    assert record.verified_content_hash == content_hash
    assert record.priority_hint is None
    assert is_default_visible(record, now=LATER) is True
    assert stale is not None
    assert stale.verified_content_hash is None
    assert is_default_visible(stale, now=LATER) is False


def test_update_rejects_old_revision_and_keeps_current_content(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_note("notes/one.md", "one", note_id="note-one", now=NOW)
    updated = store.update_note(
        "note-one",
        "two",
        expected_revision=1,
        now=LATER,
    )

    assert updated.revision == 2
    with pytest.raises(RevisionConflict):
        store.update_note(
            "note-one",
            "three",
            expected_revision=1,
            now=LATER + timedelta(minutes=1),
        )
    assert store.read_note("note-one") == "two"
    assert store.read_revision("note-one", 1) == "one"
    assert store.read_revision("note-one", 2) == "two"


def test_state_transition_creates_content_revision(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    evidence = evidence_for(store, "note-one")
    store.create_note(
        "notes/one.md",
        "one",
        note_id="note-one",
        evidence_refs=(evidence,),
        now=NOW,
    )
    stale = store.transition_state(
        "note-one",
        MemoryState.STALE,
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="obsolete",
        now=LATER,
    )

    assert stale.revision == 2
    assert store.read_revision("note-one", 2) == "one"

    updated = store.update_note(
        "note-one",
        "two",
        expected_revision=2,
        now=LATER + timedelta(minutes=1),
    )
    assert updated.revision == 3
    assert store.read_note("note-one") == "two"


def test_archived_record_can_be_restored_and_filtered(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    evidence = evidence_for(store, "note-one")
    store.create_note(
        "notes/one.md",
        "one",
        note_id="note-one",
        evidence_refs=(evidence,),
        now=NOW,
    )
    archived = store.transition_state(
        "note-one",
        MemoryState.ARCHIVED,
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="archive",
        now=LATER,
    )

    assert store.list_records(states=(MemoryState.ACTIVE,)) == ()
    assert store.list_records(states=(MemoryState.ARCHIVED,)) == (archived,)

    restored = store.transition_state(
        "note-one",
        MemoryState.ACTIVE,
        expected_revision=2,
        now=LATER + timedelta(minutes=1),
    )
    assert restored.state is MemoryState.ACTIVE
    assert store.list_records(states=(MemoryState.ACTIVE,)) == (restored,)


def test_soft_delete_removes_active_file_and_keeps_tombstone(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    evidence = evidence_for(store, "note-one")
    store.create_note(
        "notes/one.md",
        "one",
        note_id="note-one",
        evidence_refs=(evidence,),
        now=NOW,
    )

    store.delete_note(
        "note-one",
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="obsolete",
        now=LATER,
    )

    record = store.get("note-one")
    assert record is not None
    assert record.state is MemoryState.DELETED
    assert not (store.workspace.root / "notes" / "one.md").exists()
    assert store.tombstone_reason("note-one") == "obsolete"
    with pytest.raises(RecordNotFound):
        store.read_note("note-one")


def test_hard_delete_removes_record_and_revisions(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    evidence = evidence_for(store, "note-one")
    store.create_note(
        "notes/one.md",
        "one",
        note_id="note-one",
        evidence_refs=(evidence,),
        now=NOW,
    )
    revision_dir = store.workspace.revisions_dir / "note-one"
    assert revision_dir.exists()

    store.delete_note(
        "note-one",
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        hard=True,
        reason="forget",
        now=LATER,
    )

    assert store.get("note-one") is None
    assert not revision_dir.exists()
    assert store.tombstone_reason("note-one") == "forget"


def test_external_edit_is_detected(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_note("notes/one.md", "one", note_id="note-one", now=NOW)
    note_path = store.workspace.root / "notes" / "one.md"
    note_path.write_text("tampered", encoding="utf-8")

    with pytest.raises(ContentHashMismatch):
        store.read_note("note-one")


def test_evidence_append_and_read_are_monotonic(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    first = store.append_evidence(
        "session-one",
        "first event",
        kind="user_message",
        now=NOW,
    )
    second = store.append_evidence(
        "session-one",
        "second event",
        now=LATER,
    )

    assert first.event_index == 0
    assert second.event_index == 1
    assert store.read_evidence(first)["content"] == "first event"
    assert store.read_evidence(second)["content"] == "second event"
    assert store.generation().generation == 2

    note = store.create_note(
        "notes/evidence.md",
        "evidence-backed",
        note_id="note-evidence",
        evidence_refs=(first,),
        now=LATER,
    )
    assert note.evidence_refs == (first,)


def test_write_listener_runs_after_commit_with_new_generation(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    evidence = evidence_for(store, "shared")
    observed: list[int] = []
    first_note_content: list[str] = []
    hard_delete_visible: list[bool] = []

    def listener() -> None:
        generation = store.generation().generation
        observed.append(generation)
        if generation == 2:
            first_note_content.append(store.read_note("note-one"))
        if generation == 8:
            hard_delete_visible.append(store.get("note-successor") is not None)

    store.add_write_listener(listener)

    store.create_note(
        "notes/one.md",
        "one",
        note_id="note-one",
        evidence_refs=(evidence,),
        now=NOW,
    )
    store.update_note(
        "note-one",
        "two",
        expected_revision=1,
        now=LATER,
    )
    store.rename_note(
        "note-one",
        "notes/renamed.md",
        expected_revision=2,
        now=LATER + timedelta(minutes=1),
    )
    store.transition_state(
        "note-one",
        MemoryState.STALE,
        expected_revision=3,
        expected_generation=store.generation().generation,
        actor="test",
        reason="stale for listener",
        now=LATER + timedelta(minutes=2),
    )
    successor = store.create_note(
        "notes/successor.md",
        "successor",
        note_id="note-successor",
        evidence_refs=(evidence,),
        now=LATER + timedelta(minutes=3),
    )
    store.supersede_note(
        "note-one",
        successor.id,
        expected_revision=4,
        expected_generation=store.generation().generation,
        actor="test",
        reason="superseded for listener",
        now=LATER + timedelta(minutes=4),
    )
    store.delete_note(
        "note-successor",
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        hard=True,
        reason="hard delete for listener",
        now=LATER + timedelta(minutes=5),
    )
    store.append_evidence(
        "session-one",
        "committed evidence",
        now=LATER + timedelta(minutes=6),
    )

    assert observed == list(range(2, 10))
    assert first_note_content == ["one"]
    assert hard_delete_visible == [False]


def test_storage_rejects_note_paths_in_meta(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    with pytest.raises(InvalidRecordError, match=r"\.meta"):
        store.create_note(".meta/one.md", "one", note_id="note-one", now=NOW)


def test_concurrent_updates_allow_only_one_revision_winner(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_note("notes/one.md", "one", note_id="note-one", now=NOW)

    def update(content: str) -> str:
        try:
            store.update_note(
                "note-one",
                content,
                expected_revision=1,
                now=LATER,
            )
        except RevisionConflict:
            return "conflict"
        return "updated"

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(update, ("two", "three")))

    assert sorted(results) == ["conflict", "updated"]


def test_nested_distinct_locks_preserve_outer_ownership(tmp_path: Path) -> None:
    first = tmp_path / "first.lock"
    second = tmp_path / "second.lock"
    finished = threading.Event()

    def nested_locks() -> None:
        with exclusive_lock(first):
            with exclusive_lock(second):
                pass
            with exclusive_lock(first):
                pass
        finished.set()

    worker = threading.Thread(target=nested_locks, daemon=True)
    worker.start()
    worker.join(timeout=2)

    assert not worker.is_alive()
    assert finished.is_set()

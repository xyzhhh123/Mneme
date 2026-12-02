"""Concrete filesystem and SQLite store for one memory scope."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from ..domain import (
    ContentHashMismatch,
    EvidenceRef,
    GenerationConflict,
    InvalidRecordError,
    InvalidStateTransition,
    MemoryRecord,
    MemoryPriority,
    MemoryScope,
    MemoryState,
    RecordNotFound,
    RevisionConflict,
    ScopeGeneration,
    transition,
)
from ..security import safety_error, scan_memory_text
from .evidence import EvidenceLog
from .hashing import sha256_bytes, sha256_text
from .locking import exclusive_lock
from .workspace import ScopeWorkspace, scope_directory

_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    state TEXT NOT NULL,
    path TEXT NOT NULL,
    revision INTEGER NOT NULL CHECK (revision >= 1),
    content_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    valid_until TEXT,
    last_verified_at TEXT,
    verified_content_hash TEXT,
    priority_hint TEXT,
    superseded_by TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS records_live_path
ON records(path)
WHERE state != 'deleted';

CREATE INDEX IF NOT EXISTS records_state
ON records(state, path);

CREATE TABLE IF NOT EXISTS record_revisions (
    note_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    content_path TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (note_id, revision),
    FOREIGN KEY (note_id) REFERENCES records(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS evidence_refs (
    note_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    source_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    event_index INTEGER NOT NULL,
    content_hash TEXT NOT NULL,
    PRIMARY KEY (note_id, ordinal),
    FOREIGN KEY (note_id) REFERENCES records(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS scope_generation (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    scope TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    generation INTEGER NOT NULL CHECK (generation >= 0),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tombstones (
    note_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    scope_id TEXT NOT NULL,
    previous_path TEXT NOT NULL,
    reason TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    deleted_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_lifecycle_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    note_id TEXT NOT NULL,
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    expected_generation INTEGER NOT NULL,
    resulting_generation INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS memory_lifecycle_events_note
ON memory_lifecycle_events(note_id, event_id);
"""

_DESTRUCTIVE_STATES = frozenset(
    {
        MemoryState.STALE,
        MemoryState.SUPERSEDED,
        MemoryState.ARCHIVED,
        MemoryState.DELETED,
    }
)


class MemoryStore:
    """Store Markdown bodies, lifecycle metadata, revisions, and evidence."""

    def __init__(
        self,
        workspace: ScopeWorkspace,
        scope: MemoryScope,
        scope_id: str,
    ) -> None:
        if not isinstance(scope, MemoryScope):
            raise InvalidRecordError("scope must be a MemoryScope")
        if not isinstance(scope_id, str) or not scope_id.strip():
            raise InvalidRecordError("scope_id must be a non-empty string")
        self.workspace = workspace
        self.scope = scope
        self.scope_id = scope_id
        self._write_listeners: list[Callable[[], None]] = []
        self.workspace.prepare()
        self.ensure_schema()

    def add_write_listener(self, listener: Callable[[], None]) -> None:
        """Register a post-write lifecycle notification."""

        if not callable(listener):
            raise InvalidRecordError("write listener must be callable")
        if listener not in self._write_listeners:
            self._write_listeners.append(listener)

    def _notify_write(self) -> None:
        for listener in tuple(self._write_listeners):
            try:
                listener()
            except Exception:
                # Observational hooks must not make a memory write fail.
                continue

    @classmethod
    def for_home(
        cls,
        home: str | Path,
        scope: MemoryScope,
        scope_id: str,
    ) -> MemoryStore:
        return cls(
            ScopeWorkspace(scope_directory(home, scope, scope_id)),
            scope,
            scope_id,
        )

    def create_note(
        self,
        path: str,
        content: str,
        *,
        note_id: str | None = None,
        evidence_refs: Iterable[EvidenceRef] = (),
        valid_until: datetime | None = None,
        priority_hint: MemoryPriority | None = None,
        now: datetime | None = None,
    ) -> MemoryRecord:
        body = _require_content(content)
        _ensure_safe_memory(body)
        moment = _moment(now)
        resolved_id = note_id or uuid.uuid4().hex
        self.workspace.revision_path(resolved_id, 1)
        note_path = self.workspace.note_path(path)
        refs = _normalize_refs(evidence_refs)
        record = MemoryRecord(
            id=resolved_id,
            scope=self.scope,
            scope_id=self.scope_id,
            state=MemoryState.ACTIVE,
            path=path,
            revision=1,
            content_hash=sha256_text(body),
            evidence_refs=refs,
            created_at=moment,
            updated_at=moment,
            valid_until=valid_until,
            priority_hint=priority_hint,
        )
        revision_path = self.workspace.revision_path(record.id, record.revision)

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            created_revision = False
            created_current = False
            try:
                connection.execute("BEGIN IMMEDIATE")
                if self._tombstone_exists(connection, record.id):
                    raise InvalidRecordError(f"note id {record.id!r} has been deleted")
                if self._get_row(connection, record.id) is not None:
                    raise InvalidRecordError(f"note id {record.id!r} already exists")
                if self._path_in_use(connection, path):
                    raise InvalidRecordError(f"note path {path!r} is already in use")
                if note_path.exists():
                    raise InvalidRecordError(f"note path {path!r} already exists on disk")

                self._write_atomic(revision_path, body)
                created_revision = True
                self._write_atomic(note_path, body)
                created_current = True
                self._insert_record(connection, record)
                self._insert_revision(connection, record, revision_path)
                self._replace_evidence_refs(connection, record.id, refs)
                self._bump_generation(connection, moment)
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                if created_current:
                    note_path.unlink(missing_ok=True)
                if created_revision:
                    revision_path.unlink(missing_ok=True)
                raise
            finally:
                connection.close()
        self._notify_write()
        return record

    def get(self, note_id: str) -> MemoryRecord | None:
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                row = self._get_row(connection, note_id)
                return (
                    None
                    if row is None
                    else self._record_from_row(connection, row)
                )
            finally:
                connection.close()

    def list_records(
        self,
        *,
        states: Iterable[MemoryState] | None = None,
    ) -> tuple[MemoryRecord, ...]:
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                if states is None:
                    rows = connection.execute(
                        "SELECT * FROM records ORDER BY path, id"
                    ).fetchall()
                else:
                    selected = tuple(states)
                    if not selected:
                        return ()
                    if any(not isinstance(state, MemoryState) for state in selected):
                        raise InvalidRecordError(
                            "states must contain MemoryState values"
                        )
                    placeholders = ",".join("?" for _ in selected)
                    rows = connection.execute(
                        f"SELECT * FROM records WHERE state IN ({placeholders}) "
                        "ORDER BY path, id",
                        tuple(state.value for state in selected),
                    ).fetchall()
                return tuple(
                    self._record_from_row(connection, row) for row in rows
                )
            finally:
                connection.close()

    def read_note(self, note_id: str) -> str:
        with exclusive_lock(self.workspace.lock_path):
            record = self.get(note_id)
            if record is None or record.state is MemoryState.DELETED:
                raise RecordNotFound(f"memory note {note_id!r} was not found")
            path = self.workspace.note_path(record.path)
            if not path.exists():
                raise RecordNotFound(
                    f"memory note file {record.path!r} was not found"
                )
            content = path.read_text(encoding="utf-8")
            actual_hash = sha256_text(content)
            if actual_hash != record.content_hash:
                raise ContentHashMismatch(
                    f"memory note {note_id!r} content no longer matches its record"
                )
            return content

    def update_note(
        self,
        note_id: str,
        content: str,
        *,
        expected_revision: int,
        evidence_refs: Iterable[EvidenceRef] | None = None,
        now: datetime | None = None,
    ) -> MemoryRecord:
        body = _require_content(content)
        _ensure_safe_memory(body)
        moment = _moment(now)
        updated: MemoryRecord

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            new_revision_path: Path | None = None
            previous_content = ""
            try:
                connection.execute("BEGIN IMMEDIATE")
                current = self._required_record(connection, note_id)
                if current.state is MemoryState.DELETED:
                    raise RecordNotFound(f"memory note {note_id!r} was deleted")
                if expected_revision != current.revision:
                    raise RevisionConflict(
                        f"record {note_id!r} is at revision {current.revision}, "
                        f"not {expected_revision}"
                    )
                if moment < current.updated_at:
                    raise InvalidRecordError(
                        "now cannot be earlier than the record updated_at"
                    )

                previous_content = self._read_revision(current)
                refs = (
                    current.evidence_refs
                    if evidence_refs is None
                    else _normalize_refs(evidence_refs)
                )
                updated = MemoryRecord(
                    id=current.id,
                    scope=current.scope,
                    scope_id=current.scope_id,
                    state=current.state,
                    path=current.path,
                    revision=current.revision + 1,
                    content_hash=sha256_text(body),
                    evidence_refs=refs,
                    created_at=current.created_at,
                    updated_at=moment,
                    valid_until=current.valid_until,
                    last_verified_at=current.last_verified_at,
                    verified_content_hash=current.verified_content_hash,
                    priority_hint=current.priority_hint,
                    superseded_by=current.superseded_by,
                )
                new_revision_path = self.workspace.revision_path(
                    updated.id, updated.revision
                )
                self._write_atomic(new_revision_path, body)
                self._write_atomic(self.workspace.note_path(updated.path), body)
                self._update_record(connection, updated)
                self._insert_revision(connection, updated, new_revision_path)
                self._replace_evidence_refs(
                    connection, updated.id, updated.evidence_refs
                )
                self._bump_generation(connection, moment)
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                if new_revision_path is not None:
                    new_revision_path.unlink(missing_ok=True)
                if previous_content:
                    self._write_atomic(
                        self.workspace.note_path(self._required_record_path(note_id)),
                        previous_content,
                    )
                raise
            finally:
                connection.close()
        self._notify_write()
        return updated

    def verify_note(
        self,
        note_id: str,
        *,
        expected_revision: int,
        now: datetime | None = None,
    ) -> MemoryRecord:
        """Record explicit verification on the canonical MemoryRecord."""

        moment = _moment(now)
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 1
        ):
            raise InvalidRecordError("expected_revision must be a positive integer")
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                current = self._required_record(connection, note_id)
                if current.state is not MemoryState.ACTIVE:
                    raise InvalidStateTransition(
                        f"record {note_id!r} is not active"
                    )
                if expected_revision != current.revision:
                    raise RevisionConflict(
                        f"record {note_id!r} is at revision {current.revision}, "
                        f"not {expected_revision}"
                    )
                if moment < current.updated_at:
                    raise InvalidRecordError(
                        "now cannot be earlier than the record updated_at"
                    )
                updated = replace(
                    current,
                    updated_at=moment,
                    last_verified_at=moment,
                    verified_content_hash=current.content_hash,
                )
                self._update_record(connection, updated)
                self._bump_generation(connection, moment)
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()
        self._notify_write()
        return updated

    def set_valid_until(
        self,
        note_id: str,
        valid_until: datetime | None,
        *,
        expected_revision: int,
        now: datetime | None = None,
    ) -> MemoryRecord:
        """Set or clear the canonical validity deadline."""

        moment = _moment(now)
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 1
        ):
            raise InvalidRecordError("expected_revision must be a positive integer")
        if valid_until is not None:
            if valid_until.tzinfo is None or valid_until.utcoffset() is None:
                raise InvalidRecordError("valid_until must be timezone-aware")
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                current = self._required_record(connection, note_id)
                if current.state is not MemoryState.ACTIVE:
                    raise InvalidStateTransition(
                        f"record {note_id!r} is not active"
                    )
                if expected_revision != current.revision:
                    raise RevisionConflict(
                        f"record {note_id!r} is at revision {current.revision}, "
                        f"not {expected_revision}"
                    )
                if moment < current.updated_at:
                    raise InvalidRecordError(
                        "now cannot be earlier than the record updated_at"
                    )
                updated = replace(
                    current,
                    updated_at=moment,
                    valid_until=valid_until,
                )
                self._update_record(connection, updated)
                self._bump_generation(connection, moment)
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()
        self._notify_write()
        return updated

    def set_priority_hint(
        self,
        note_id: str,
        priority_hint: MemoryPriority | None,
        *,
        expected_revision: int,
        now: datetime | None = None,
    ) -> MemoryRecord:
        """Set or clear explicit Bootstrap priority."""

        moment = _moment(now)
        if priority_hint is not None and not isinstance(
            priority_hint,
            MemoryPriority,
        ):
            raise InvalidRecordError("priority_hint must be a MemoryPriority")
        if (
            isinstance(expected_revision, bool)
            or not isinstance(expected_revision, int)
            or expected_revision < 1
        ):
            raise InvalidRecordError("expected_revision must be a positive integer")
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                current = self._required_record(connection, note_id)
                if current.state is not MemoryState.ACTIVE:
                    raise InvalidStateTransition(
                        f"record {note_id!r} is not active"
                    )
                if expected_revision != current.revision:
                    raise RevisionConflict(
                        f"record {note_id!r} is at revision {current.revision}, "
                        f"not {expected_revision}"
                    )
                if moment < current.updated_at:
                    raise InvalidRecordError(
                        "now cannot be earlier than the record updated_at"
                    )
                updated = replace(
                    current,
                    updated_at=moment,
                    priority_hint=priority_hint,
                )
                self._update_record(connection, updated)
                self._bump_generation(connection, moment)
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()
        self._notify_write()
        return updated

    def rename_note(
        self,
        note_id: str,
        new_path: str,
        *,
        expected_revision: int,
        now: datetime | None = None,
    ) -> MemoryRecord:
        moment = _moment(now)
        new_path = self.workspace.note_path(new_path).relative_to(
            self.workspace.root
        ).as_posix()
        updated: MemoryRecord

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            new_revision_path: Path | None = None
            moved = False
            old_path: Path | None = None
            target_path: Path | None = None
            try:
                connection.execute("BEGIN IMMEDIATE")
                current = self._required_record(connection, note_id)
                if current.state is MemoryState.DELETED:
                    raise RecordNotFound(f"memory note {note_id!r} was deleted")
                if expected_revision != current.revision:
                    raise RevisionConflict(
                        f"record {note_id!r} is at revision {current.revision}, "
                        f"not {expected_revision}"
                    )
                if current.path == new_path:
                    raise InvalidRecordError("new_path is unchanged")
                if self._path_in_use(connection, new_path):
                    raise InvalidRecordError(f"note path {new_path!r} is already in use")
                content = self._verified_content(current)
                old_path = self.workspace.note_path(current.path)
                target_path = self.workspace.note_path(new_path)
                if target_path.exists():
                    raise InvalidRecordError(f"note path {new_path!r} already exists")
                target_path.parent.mkdir(parents=True, exist_ok=True)
                os.replace(old_path, target_path)
                moved = True
                updated = MemoryRecord(
                    id=current.id,
                    scope=current.scope,
                    scope_id=current.scope_id,
                    state=current.state,
                    path=new_path,
                    revision=current.revision + 1,
                    content_hash=current.content_hash,
                    evidence_refs=current.evidence_refs,
                    created_at=current.created_at,
                    updated_at=moment,
                    valid_until=current.valid_until,
                    last_verified_at=current.last_verified_at,
                    verified_content_hash=current.verified_content_hash,
                    priority_hint=current.priority_hint,
                    superseded_by=current.superseded_by,
                )
                new_revision_path = self.workspace.revision_path(
                    updated.id, updated.revision
                )
                self._write_atomic(new_revision_path, content)
                self._update_record(connection, updated)
                self._insert_revision(connection, updated, new_revision_path)
                self._bump_generation(connection, moment)
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                if new_revision_path is not None:
                    new_revision_path.unlink(missing_ok=True)
                if moved and old_path is not None and target_path is not None:
                    old_path.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(target_path, old_path)
                raise
            finally:
                connection.close()
        self._notify_write()
        return updated

    def transition_state(
        self,
        note_id: str,
        target: MemoryState,
        *,
        expected_revision: int,
        expected_generation: int | None = None,
        actor: str = "",
        reason: str = "",
        evidence_refs: Iterable[EvidenceRef] = (),
        now: datetime | None = None,
        _superseded_by: str | None = None,
    ) -> MemoryRecord:
        moment = _moment(now)

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            new_revision_path: Path | None = None
            try:
                connection.execute("BEGIN IMMEDIATE")
                current = self._required_record(connection, note_id)
                current_generation, merged_refs = self._lifecycle_context(
                    connection,
                    current,
                    target,
                    expected_generation=expected_generation,
                    actor=actor,
                    reason=reason,
                    evidence_refs=evidence_refs,
                )
                content = self._verified_content(current)
                updated = transition(
                    current,
                    target,
                    expected_revision=expected_revision,
                    now=moment,
                )
                updated = replace(updated, evidence_refs=merged_refs)
                if _superseded_by is not None:
                    updated = replace(updated, superseded_by=_superseded_by)
                new_revision_path = self.workspace.revision_path(
                    updated.id, updated.revision
                )
                self._write_atomic(new_revision_path, content)
                self._update_record(connection, updated)
                self._replace_evidence_refs(
                    connection,
                    updated.id,
                    updated.evidence_refs,
                )
                self._insert_revision(connection, updated, new_revision_path)
                if target is MemoryState.DELETED:
                    self._write_tombstone(
                        connection,
                        updated,
                        reason=reason.strip() or "deleted",
                        moment=moment,
                    )
                generation_after = self._bump_generation(connection, moment)
                if target in _DESTRUCTIVE_STATES:
                    self._insert_lifecycle_event(
                        connection,
                        note_id=note_id,
                        from_state=current.state,
                        to_state=target,
                        actor=actor,
                        reason=reason,
                        evidence_refs=merged_refs,
                        expected_generation=current_generation,
                        resulting_generation=generation_after,
                        moment=moment,
                    )
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                if new_revision_path is not None:
                    new_revision_path.unlink(missing_ok=True)
                raise
            finally:
                connection.close()

        if target is MemoryState.DELETED:
            self.workspace.note_path(updated.path).unlink(missing_ok=True)
        self._notify_write()
        return updated

    def supersede_note(
        self,
        note_id: str,
        successor_id: str,
        *,
        expected_revision: int,
        expected_generation: int,
        actor: str,
        reason: str,
        evidence_refs: Iterable[EvidenceRef] = (),
        now: datetime | None = None,
    ) -> MemoryRecord:
        if note_id == successor_id:
            raise InvalidRecordError("a note cannot supersede itself")
        if not isinstance(reason, str) or not reason.strip():
            raise InvalidRecordError("supersede requires reason")
        successor = self.get(successor_id)
        if successor is None or successor.state is not MemoryState.ACTIVE:
            raise RecordNotFound(f"successor note {successor_id!r} was not found")
        updated = self.transition_state(
            note_id,
            MemoryState.SUPERSEDED,
            expected_revision=expected_revision,
            expected_generation=expected_generation,
            actor=actor,
            reason=f"{reason.strip()}; superseded-by:{successor_id}",
            evidence_refs=evidence_refs,
            now=now,
            _superseded_by=successor_id,
        )
        return updated

    def delete_note(
        self,
        note_id: str,
        *,
        expected_revision: int,
        expected_generation: int | None = None,
        actor: str = "",
        hard: bool = False,
        reason: str = "",
        evidence_refs: Iterable[EvidenceRef] = (),
        now: datetime | None = None,
    ) -> None:
        moment = _moment(now)
        if not hard:
            self.transition_state(
                note_id,
                MemoryState.DELETED,
                expected_revision=expected_revision,
                expected_generation=expected_generation,
                actor=actor,
                reason=reason,
                evidence_refs=evidence_refs,
                now=moment,
            )
            return

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                current = self._required_record(connection, note_id)
                current_generation, merged_refs = self._lifecycle_context(
                    connection,
                    current,
                    MemoryState.DELETED,
                    expected_generation=expected_generation,
                    actor=actor,
                    reason=reason,
                    evidence_refs=evidence_refs,
                )
                deleted = (
                    current
                    if current.state is MemoryState.DELETED
                    else transition(
                        current,
                        MemoryState.DELETED,
                        expected_revision=expected_revision,
                        now=moment,
                    )
                )
                deleted = replace(deleted, evidence_refs=merged_refs)
                if current.state is MemoryState.DELETED:
                    if expected_revision != current.revision:
                        raise RevisionConflict(
                            f"record {note_id!r} is at revision {current.revision}, "
                            f"not {expected_revision}"
                        )
                self._write_tombstone(
                    connection,
                    deleted,
                    reason=reason,
                    moment=moment,
                )
                connection.execute("DELETE FROM records WHERE id = ?", (note_id,))
                generation_after = self._bump_generation(connection, moment)
                self._insert_lifecycle_event(
                    connection,
                    note_id=note_id,
                    from_state=current.state,
                    to_state=MemoryState.DELETED,
                    actor=actor,
                    reason=reason,
                    evidence_refs=merged_refs,
                    expected_generation=current_generation,
                    resulting_generation=generation_after,
                    moment=moment,
                )
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()

        self.workspace.note_path(deleted.path).unlink(missing_ok=True)
        revision_dir = self.workspace.revisions_dir / note_id
        if revision_dir.exists():
            shutil.rmtree(revision_dir)
        self._notify_write()

    def read_revision(self, note_id: str, revision: int) -> str:
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                row = connection.execute(
                    "SELECT content_path, content_hash FROM record_revisions "
                    "WHERE note_id = ? AND revision = ?",
                    (note_id, revision),
                ).fetchone()
                if row is None:
                    raise RecordNotFound(
                        f"memory note {note_id!r} revision {revision} was not found"
                    )
                path = self.workspace.root / str(row["content_path"])
                if not path.exists():
                    raise RecordNotFound(f"revision file {path} was not found")
                content = path.read_text(encoding="utf-8")
                if sha256_text(content) != row["content_hash"]:
                    raise ContentHashMismatch(
                        f"memory note {note_id!r} revision {revision} is corrupted"
                    )
                return content
            finally:
                connection.close()

    def generation(self) -> ScopeGeneration:
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                row = connection.execute(
                    "SELECT * FROM scope_generation WHERE singleton = 1"
                ).fetchone()
                if row is None:
                    raise RecordNotFound("scope generation row is missing")
                return ScopeGeneration(
                    scope=MemoryScope(row["scope"]),
                    scope_id=row["scope_id"],
                    generation=row["generation"],
                    updated_at=datetime.fromisoformat(row["updated_at"]),
                )
            finally:
                connection.close()

    def tombstone_reason(self, note_id: str) -> str | None:
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                row = connection.execute(
                    "SELECT reason FROM tombstones WHERE note_id = ?",
                    (note_id,),
                ).fetchone()
                return None if row is None else str(row["reason"])
            finally:
                connection.close()

    def append_evidence(
        self,
        session_id: str,
        content: str,
        *,
        kind: str = "event",
        metadata: dict[str, object] | None = None,
        now: datetime | None = None,
    ) -> EvidenceRef:
        moment = _moment(now)
        ref = EvidenceLog(self.workspace).append(
            session_id,
            content,
            kind=kind,
            metadata=metadata,
            now=moment,
        )
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                self._bump_generation(connection, moment)
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()
        self._notify_write()
        return ref

    def read_evidence(self, ref: EvidenceRef) -> dict[str, object]:
        with exclusive_lock(self.workspace.lock_path):
            return EvidenceLog(self.workspace).read(ref)

    def ensure_schema(self) -> None:
        """Apply idempotent store schema migrations."""

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("PRAGMA journal_mode = WAL")
                connection.execute("PRAGMA synchronous = FULL")
                connection.executescript(_SCHEMA)
                columns = {
                    row["name"]
                    for row in connection.execute("PRAGMA table_info(records)")
                }
                if "superseded_by" not in columns:
                    connection.execute(
                        "ALTER TABLE records ADD COLUMN superseded_by TEXT"
                    )
                if "verified_content_hash" not in columns:
                    connection.execute(
                        "ALTER TABLE records ADD COLUMN verified_content_hash TEXT"
                    )
                    connection.execute(
                        "UPDATE records SET verified_content_hash = content_hash "
                        "WHERE last_verified_at IS NOT NULL "
                        "AND datetime(last_verified_at) >= datetime(updated_at)"
                    )
                if "priority_hint" not in columns:
                    connection.execute(
                        "ALTER TABLE records ADD COLUMN priority_hint TEXT"
                    )
                row = connection.execute(
                    "SELECT scope, scope_id FROM scope_generation WHERE singleton = 1"
                ).fetchone()
                if row is None:
                    now = datetime.now(timezone.utc).isoformat()
                    connection.execute(
                        "INSERT INTO scope_generation "
                        "(singleton, scope, scope_id, generation, updated_at) "
                        "VALUES (1, ?, ?, 0, ?)",
                        (self.scope.value, self.scope_id, now),
                    )
                    connection.commit()
                elif (
                    row["scope"] != self.scope.value
                    or row["scope_id"] != self.scope_id
                ):
                    raise InvalidRecordError(
                        "workspace belongs to a different memory scope"
                    )
            finally:
                connection.close()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.workspace.db_path,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def _get_row(
        self,
        connection: sqlite3.Connection,
        note_id: str,
    ) -> sqlite3.Row | None:
        return connection.execute(
            "SELECT * FROM records WHERE id = ?",
            (note_id,),
        ).fetchone()

    def _required_record(
        self,
        connection: sqlite3.Connection,
        note_id: str,
    ) -> MemoryRecord:
        row = self._get_row(connection, note_id)
        if row is None:
            raise RecordNotFound(f"memory note {note_id!r} was not found")
        return self._record_from_row(connection, row)

    def _required_record_path(self, note_id: str) -> str:
        record = self.get(note_id)
        if record is None:
            raise RecordNotFound(f"memory note {note_id!r} was not found")
        return record.path

    def _record_from_row(
        self,
        connection: sqlite3.Connection,
        row: sqlite3.Row,
    ) -> MemoryRecord:
        refs = tuple(
            EvidenceRef(
                source_id=item["source_id"],
                session_id=item["session_id"],
                event_index=item["event_index"],
                content_hash=item["content_hash"],
            )
            for item in connection.execute(
                "SELECT * FROM evidence_refs WHERE note_id = ? ORDER BY ordinal",
                (row["id"],),
            )
        )
        return MemoryRecord(
            id=row["id"],
            scope=MemoryScope(row["scope"]),
            scope_id=row["scope_id"],
            state=MemoryState(row["state"]),
            path=row["path"],
            revision=row["revision"],
            content_hash=row["content_hash"],
            evidence_refs=refs,
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            valid_until=(
                None
                if row["valid_until"] is None
                else datetime.fromisoformat(row["valid_until"])
            ),
            last_verified_at=(
                None
                if row["last_verified_at"] is None
                else datetime.fromisoformat(row["last_verified_at"])
            ),
            verified_content_hash=row["verified_content_hash"],
            priority_hint=(
                None
                if row["priority_hint"] is None
                else MemoryPriority(row["priority_hint"])
            ),
            superseded_by=row["superseded_by"],
        )

    def _insert_record(
        self,
        connection: sqlite3.Connection,
        record: MemoryRecord,
    ) -> None:
        connection.execute(
            "INSERT INTO records "
            "(id, scope, scope_id, state, path, revision, content_hash, "
            "created_at, updated_at, valid_until, last_verified_at, "
            "verified_content_hash, priority_hint, superseded_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            self._record_values(record),
        )

    def _update_record(
        self,
        connection: sqlite3.Connection,
        record: MemoryRecord,
    ) -> None:
        connection.execute(
            "UPDATE records SET "
            "state = ?, path = ?, revision = ?, content_hash = ?, "
            "updated_at = ?, valid_until = ?, last_verified_at = ?, "
            "verified_content_hash = ?, priority_hint = ?, "
            "superseded_by = ? "
            "WHERE id = ?",
            (
                record.state.value,
                record.path,
                record.revision,
                record.content_hash,
                record.updated_at.isoformat(),
                None if record.valid_until is None else record.valid_until.isoformat(),
                (
                    None
                    if record.last_verified_at is None
                    else record.last_verified_at.isoformat()
                ),
                record.verified_content_hash,
                (
                    None
                    if record.priority_hint is None
                    else record.priority_hint.value
                ),
                record.superseded_by,
                record.id,
            ),
        )

    @staticmethod
    def _record_values(record: MemoryRecord) -> tuple[object, ...]:
        return (
            record.id,
            record.scope.value,
            record.scope_id,
            record.state.value,
            record.path,
            record.revision,
            record.content_hash,
            record.created_at.isoformat(),
            record.updated_at.isoformat(),
            None if record.valid_until is None else record.valid_until.isoformat(),
            (
                None
                if record.last_verified_at is None
                else record.last_verified_at.isoformat()
            ),
            record.verified_content_hash,
            (
                None
                if record.priority_hint is None
                else record.priority_hint.value
            ),
            record.superseded_by,
        )

    def _insert_revision(
        self,
        connection: sqlite3.Connection,
        record: MemoryRecord,
        path: Path,
    ) -> None:
        relative = path.relative_to(self.workspace.root).as_posix()
        connection.execute(
            "INSERT INTO record_revisions "
            "(note_id, revision, content_hash, content_path, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                record.id,
                record.revision,
                record.content_hash,
                relative,
                record.updated_at.isoformat(),
            ),
        )

    @staticmethod
    def _replace_evidence_refs(
        connection: sqlite3.Connection,
        note_id: str,
        refs: tuple[EvidenceRef, ...],
    ) -> None:
        connection.execute("DELETE FROM evidence_refs WHERE note_id = ?", (note_id,))
        connection.executemany(
            "INSERT INTO evidence_refs "
            "(note_id, ordinal, source_id, session_id, event_index, content_hash) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (
                (
                    note_id,
                    index,
                    ref.source_id,
                    ref.session_id,
                    ref.event_index,
                    ref.content_hash,
                )
                for index, ref in enumerate(refs)
            ),
        )

    @staticmethod
    def _path_in_use(
        connection: sqlite3.Connection,
        path: str,
    ) -> bool:
        return connection.execute(
            "SELECT 1 FROM records WHERE path = ? AND state != 'deleted'",
            (path,),
        ).fetchone() is not None

    @staticmethod
    def _tombstone_exists(
        connection: sqlite3.Connection,
        note_id: str,
    ) -> bool:
        return connection.execute(
            "SELECT 1 FROM tombstones WHERE note_id = ?",
            (note_id,),
        ).fetchone() is not None

    def _write_tombstone(
        self,
        connection: sqlite3.Connection,
        record: MemoryRecord,
        *,
        reason: str,
        moment: datetime,
    ) -> None:
        connection.execute(
            "INSERT INTO tombstones "
            "(note_id, scope, scope_id, previous_path, reason, content_hash, deleted_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(note_id) DO UPDATE SET "
            "reason = excluded.reason, deleted_at = excluded.deleted_at",
            (
                record.id,
                record.scope.value,
                record.scope_id,
                record.path,
                reason,
                record.content_hash,
                moment.isoformat(),
            ),
        )

    def _lifecycle_context(
        self,
        connection: sqlite3.Connection,
        current: MemoryRecord,
        target: MemoryState,
        *,
        expected_generation: int | None,
        actor: str,
        reason: str,
        evidence_refs: Iterable[EvidenceRef],
    ) -> tuple[int, tuple[EvidenceRef, ...]]:
        current_generation = self._generation_value(connection)
        incoming = _normalize_refs(evidence_refs)
        for ref in incoming:
            EvidenceLog(self.workspace).read(ref)
        merged = tuple(
            {
                (ref.source_id, ref.content_hash): ref
                for ref in (*current.evidence_refs, *incoming)
            }.values()
        )
        if target in _DESTRUCTIVE_STATES:
            if not isinstance(expected_generation, int) or isinstance(
                expected_generation,
                bool,
            ):
                raise InvalidRecordError(
                    "destructive transition requires expected_generation"
                )
            if expected_generation != current_generation:
                raise GenerationConflict(
                    f"scope generation is {current_generation}, "
                    f"not {expected_generation}"
                )
            if not isinstance(actor, str) or not actor.strip():
                raise InvalidRecordError(
                    "destructive transition requires actor"
                )
            if not isinstance(reason, str) or not reason.strip():
                raise InvalidRecordError(
                    "destructive transition requires reason"
                )
            if not merged:
                raise InvalidRecordError(
                    "destructive transition requires evidence"
                )
        elif (
            expected_generation is not None
            and expected_generation != current_generation
        ):
            raise GenerationConflict(
                f"scope generation is {current_generation}, "
                f"not {expected_generation}"
            )
        return current_generation, merged

    def _insert_lifecycle_event(
        self,
        connection: sqlite3.Connection,
        *,
        note_id: str,
        from_state: MemoryState,
        to_state: MemoryState,
        actor: str,
        reason: str,
        evidence_refs: tuple[EvidenceRef, ...],
        expected_generation: int,
        resulting_generation: int,
        moment: datetime,
    ) -> None:
        connection.execute(
            "INSERT INTO memory_lifecycle_events "
            "(note_id, from_state, to_state, actor, reason, evidence_json, "
            "expected_generation, resulting_generation, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                note_id,
                from_state.value,
                to_state.value,
                actor.strip(),
                reason.strip(),
                json.dumps(
                    [ref.source_id for ref in evidence_refs],
                    ensure_ascii=False,
                ),
                expected_generation,
                resulting_generation,
                moment.isoformat(),
            ),
        )

    def lifecycle_events(
        self,
        note_id: str | None = None,
    ) -> tuple[dict[str, object], ...]:
        """Return durable destructive-transition audit rows."""

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                if note_id is None:
                    rows = connection.execute(
                        "SELECT * FROM memory_lifecycle_events ORDER BY event_id"
                    ).fetchall()
                else:
                    rows = connection.execute(
                        "SELECT * FROM memory_lifecycle_events "
                        "WHERE note_id = ? ORDER BY event_id",
                        (note_id,),
                    ).fetchall()
                return tuple(
                    {
                        "event_id": row["event_id"],
                        "note_id": row["note_id"],
                        "from_state": row["from_state"],
                        "to_state": row["to_state"],
                        "actor": row["actor"],
                        "reason": row["reason"],
                        "evidence": tuple(json.loads(row["evidence_json"])),
                        "expected_generation": row["expected_generation"],
                        "resulting_generation": row["resulting_generation"],
                        "created_at": datetime.fromisoformat(row["created_at"]),
                    }
                    for row in rows
                )
            finally:
                connection.close()

    @staticmethod
    def _generation_value(connection: sqlite3.Connection) -> int:
        row = connection.execute(
            "SELECT generation FROM scope_generation WHERE singleton = 1"
        ).fetchone()
        if row is None:
            raise RecordNotFound("scope generation row is missing")
        return int(row["generation"])

    def _bump_generation(
        self,
        connection: sqlite3.Connection,
        moment: datetime,
    ) -> int:
        connection.execute(
            "UPDATE scope_generation SET "
            "generation = generation + 1, updated_at = ? "
            "WHERE singleton = 1",
            (moment.isoformat(),),
        )
        return self._generation_value(connection)

    def _read_revision(self, record: MemoryRecord) -> str:
        return self.read_revision(record.id, record.revision)

    def _verified_content(self, record: MemoryRecord) -> str:
        path = self.workspace.note_path(record.path)
        if not path.exists():
            raise RecordNotFound(f"memory note file {record.path!r} was not found")
        content = path.read_text(encoding="utf-8")
        if sha256_text(content) != record.content_hash:
            raise ContentHashMismatch(
                f"memory note {record.id!r} content no longer matches its record"
            )
        return content

    @staticmethod
    def _write_atomic(path: Path, content: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content.encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise


def _require_content(content: object) -> str:
    if not isinstance(content, str):
        raise InvalidRecordError("note content must be a string")
    return content


def _normalize_refs(values: Iterable[EvidenceRef]) -> tuple[EvidenceRef, ...]:
    refs = tuple(values)
    if any(not isinstance(ref, EvidenceRef) for ref in refs):
        raise InvalidRecordError("evidence_refs must contain EvidenceRef values")
    return refs


def _moment(value: datetime | None) -> datetime:
    moment = value or datetime.now(timezone.utc)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise InvalidRecordError("now must be timezone-aware")
    return moment.astimezone(timezone.utc)


def _ensure_safe_memory(content: str) -> None:
    findings = scan_memory_text(content)
    if findings:
        raise InvalidRecordError(safety_error(findings))

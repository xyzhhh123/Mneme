"""Top-level facade for a standalone Mneme scope."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Iterable
from datetime import datetime

from .bootstrap import BootstrapBuilder
from .domain import MemoryPriority, MemoryRecord, MemoryState
from .dreaming import (
    DreamingEngine,
    DreamingScheduler,
    DreamingService,
    ScopeConsolidationPolicy,
    ScopeConsolidationResult,
)
from .domain import EvidenceRef
from .index import EvidenceIndex, MemoryIndex
from .retrieval import RetrievalService, SearchRequest, SearchResults
from .storage import MemoryStore
from .storage.locking import exclusive_lock
from .usage import UsageStore


@dataclass(frozen=True, slots=True)
class MnemeStatus:
    generation: int
    records: int
    active_records: int
    evidence_documents: int
    indexed_units: int


@dataclass(frozen=True, slots=True)
class SessionBinding:
    session_id: str
    generation: int
    bootstrap_text: str


class MnemeCore:
    """Concrete facade without Harness or provider configuration."""

    def __init__(
        self,
        store: MemoryStore,
        index: MemoryIndex,
        evidence_index: EvidenceIndex,
        retrieval: RetrievalService,
        usage: UsageStore,
        bootstrap: BootstrapBuilder,
    ) -> None:
        self.store = store
        self.index = index
        self.evidence_index = evidence_index
        self.retrieval = retrieval
        self.usage = usage
        self.bootstrap = bootstrap
        self.dreaming_engine = DreamingEngine(store, index)
        self.dreaming = DreamingService(evidence_index, self.dreaming_engine, usage)
        self.scheduler = DreamingScheduler(store, evidence_index)

    def status(self) -> MnemeStatus:
        with exclusive_lock(self.store.workspace.lock_path):
            records = self.store.list_records()
            return MnemeStatus(
                generation=self.store.generation().generation,
                records=len(records),
                active_records=len(
                    self.store.list_records(states=(MemoryState.ACTIVE,))
                ),
                evidence_documents=len(self.evidence_index.documents()),
                indexed_units=len(self.index.units()),
            )

    def search(self, request: SearchRequest) -> SearchResults:
        return self.retrieval.search(request)

    def begin_session(
        self,
        session_id: str,
        *,
        token_budget: int,
    ) -> SessionBinding:
        context = self.bootstrap.build(token_budget=token_budget)
        return SessionBinding(
            session_id=session_id,
            generation=context.memory_generation,
            bootstrap_text=context.text,
        )

    def append_events(
        self,
        session_id: str,
        events: Iterable[tuple[str, str]],
    ) -> tuple[EvidenceRef, ...]:
        return tuple(
            self.store.append_evidence(session_id, content, kind=kind)
            for kind, content in events
        )

    def seal_session(self, session_id: str) -> int:
        self.evidence_index.rebuild_session(session_id)
        return self.scheduler.enqueue_pending_sessions()

    def schedule_dream(self) -> int:
        return self.scheduler.enqueue_pending_sessions()

    def consolidate_scope(
        self,
        *,
        cursor: str = "",
        policy: ScopeConsolidationPolicy | None = None,
    ) -> ScopeConsolidationResult:
        return self.dreaming.consolidate_scope(cursor=cursor, policy=policy)

    def forget(
        self,
        note_id: str,
        *,
        expected_revision: int,
        expected_generation: int,
        actor: str,
        hard: bool = False,
        reason: str = "",
        evidence_refs: Iterable[EvidenceRef] = (),
    ) -> None:
        with exclusive_lock(self.store.workspace.lock_path):
            self.store.delete_note(
                note_id,
                expected_revision=expected_revision,
                expected_generation=expected_generation,
                actor=actor,
                hard=hard,
                reason=reason,
                evidence_refs=evidence_refs,
            )
            self.index.rebuild_note(self.store, note_id)

    def verify(
        self,
        note_id: str,
        *,
        expected_revision: int,
        now: datetime | None = None,
    ) -> MemoryRecord:
        record = self.store.verify_note(
            note_id,
            expected_revision=expected_revision,
            now=now,
        )
        self.index.rebuild_note(self.store, note_id)
        return record

    def set_valid_until(
        self,
        note_id: str,
        valid_until: datetime | None,
        *,
        expected_revision: int,
        now: datetime | None = None,
    ) -> MemoryRecord:
        record = self.store.set_valid_until(
            note_id,
            valid_until,
            expected_revision=expected_revision,
            now=now,
        )
        self.index.rebuild_note(self.store, note_id)
        return record

    def set_priority_hint(
        self,
        note_id: str,
        priority_hint: MemoryPriority | None,
        *,
        expected_revision: int,
        now: datetime | None = None,
    ) -> MemoryRecord:
        record = self.store.set_priority_hint(
            note_id,
            priority_hint,
            expected_revision=expected_revision,
            now=now,
        )
        self.index.rebuild_note(self.store, note_id)
        return record

    def export(self) -> dict[str, object]:
        with exclusive_lock(self.store.workspace.lock_path):
            return {
                "generation": self.store.generation().generation,
                "records": [
                    _record_dict(record) for record in self.store.list_records()
                ],
                "evidence": [
                    {
                        "source_id": document.source_id,
                        "session_id": document.session_id,
                        "event_index": document.event_index,
                        "kind": document.kind,
                        "content_hash": document.content_hash,
                        "created_at": document.created_at.isoformat(),
                    }
                    for document in self.evidence_index.documents()
                ],
                "usage": {
                    note_id: _usage_dict(record)
                    for note_id, record in self.usage.all().items()
                },
                "lifecycle_events": [
                    {
                        **event,
                        "evidence": list(event["evidence"]),
                        "created_at": event["created_at"].isoformat(),
                    }
                    for event in self.store.lifecycle_events()
                ],
            }


def _record_dict(record: object) -> dict[str, object]:
    return {
        "id": record.id,
        "scope": record.scope.value,
        "scope_id": record.scope_id,
        "state": record.state.value,
        "representation": record.representation.value,
        "path": record.path,
        "revision": record.revision,
        "content_hash": record.content_hash,
        "evidence_refs": [ref.source_id for ref in record.evidence_refs],
        "created_at": record.created_at.isoformat(),
        "updated_at": record.updated_at.isoformat(),
        "valid_until": (
            None if record.valid_until is None else record.valid_until.isoformat()
        ),
        "last_verified_at": (
            None
            if record.last_verified_at is None
            else record.last_verified_at.isoformat()
        ),
        "verified_content_hash": record.verified_content_hash,
        "priority_hint": (
            None if record.priority_hint is None else record.priority_hint.value
        ),
        "superseded_by": record.superseded_by,
    }


def _usage_dict(record: object) -> dict[str, object]:
    return {
        "note_id": record.note_id,
        "retrieval_count": record.retrieval_count,
        "read_count": record.read_count,
        "citation_count": record.citation_count,
        "last_retrieved_at": (
            None if record.last_retrieved_at is None else record.last_retrieved_at.isoformat()
        ),
        "last_read_at": (
            None if record.last_read_at is None else record.last_read_at.isoformat()
        ),
        "last_used_at": (
            None if record.last_used_at is None else record.last_used_at.isoformat()
        ),
    }

"""Stage B helpers that turn a validated candidate into a memory patch."""

from __future__ import annotations

from ..domain import EvidenceRef, InvalidRecordError, MemoryState
from ..storage.hashing import sha256_text
from ..storage import MemoryStore
from .types import CandidateDraft, DreamOperation, DreamOperationKind, DreamPatch


def patch_for_candidate(
    store: MemoryStore,
    candidate: CandidateDraft,
    *,
    base_generation: int,
) -> DreamPatch:
    """Create or update one note while preserving existing record identity."""

    record = store.get(candidate.note_id) if candidate.note_id else None
    if record is None:
        record = next(
            (
                item
                for item in store.list_records(
                    states=(
                        MemoryState.ACTIVE,
                        MemoryState.STALE,
                        MemoryState.ARCHIVED,
                    )
                )
                if item.path == candidate.path
            ),
            None,
        )
    if record is None:
        content_hash = sha256_text(candidate.content)
        record = next(
            (
                item
                for item in store.list_records(states=(MemoryState.ACTIVE,))
                if item.content_hash == content_hash
            ),
            None,
        )
    if record is not None and record.state is MemoryState.DELETED:
        raise InvalidRecordError("cannot consolidate into a deleted memory note")

    if record is None:
        return DreamPatch(
            base_generation=base_generation,
            operations=(
                DreamOperation(
                    kind=DreamOperationKind.CREATE,
                    note_id=candidate.note_id,
                    path=candidate.path,
                    content=candidate.content,
                    evidence_refs=candidate.evidence_refs,
                ),
            ),
        )
    merged_refs = _merge_refs(record.evidence_refs, candidate.evidence_refs)
    return DreamPatch(
        base_generation=base_generation,
        operations=(
            DreamOperation(
                kind=DreamOperationKind.UPDATE,
                note_id=record.id,
                content=candidate.content,
                expected_revision=record.revision,
                evidence_refs=merged_refs,
            ),
        ),
    )


def _merge_refs(
    existing: tuple[EvidenceRef, ...],
    incoming: tuple[EvidenceRef, ...],
) -> tuple[EvidenceRef, ...]:
    return tuple(
        {
            (ref.session_id, ref.event_index, ref.content_hash): ref
            for ref in (*existing, *incoming)
        }.values()
    )

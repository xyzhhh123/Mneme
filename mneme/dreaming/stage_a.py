"""Stage A: collect session evidence and validate a candidate memory note."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from ..domain import EvidenceRef, InvalidRecordError
from ..index import EvidenceIndex
from .types import CandidateDraft, SessionObservation

CandidateGenerator = Callable[[SessionObservation], Awaitable[CandidateDraft]]


def observe_session(
    index: EvidenceIndex,
    session_id: str,
) -> SessionObservation:
    documents = index.documents(session_id)
    if not documents:
        raise InvalidRecordError(f"no evidence documents for session {session_id!r}")
    refs = tuple(
        EvidenceRef(
            source_id=document.source_id,
            session_id=document.session_id,
            event_index=document.event_index,
            content_hash=document.content_hash,
        )
        for document in documents
    )
    events = tuple(
        {
            "source_id": document.source_id,
            "event_index": document.event_index,
            "kind": document.kind,
            "content": document.content,
            "created_at": document.created_at.isoformat(),
        }
        for document in documents
    )
    transcript = "\n\n".join(
        f"[{event['event_index']}] {event['kind']}\n{event['content']}"
        for event in events
    )
    return SessionObservation(
        session_id=session_id,
        evidence_refs=refs,
        events=events,
        transcript=transcript,
    )


async def build_candidate(
    observation: SessionObservation,
    generate: CandidateGenerator,
) -> CandidateDraft:
    draft = await generate(observation)
    allowed = {
        (ref.session_id, ref.event_index, ref.content_hash)
        for ref in observation.evidence_refs
    }
    unknown = [
        ref
        for ref in draft.evidence_refs
        if (ref.session_id, ref.event_index, ref.content_hash) not in allowed
    ]
    if unknown:
        raise InvalidRecordError("candidate cites evidence outside its source session")
    if not draft.evidence_refs:
        draft = CandidateDraft(
            path=draft.path,
            content=draft.content,
            evidence_refs=observation.evidence_refs,
            note_id=draft.note_id,
        )
    return draft

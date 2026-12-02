from dataclasses import replace
from datetime import datetime, timezone

import pytest

from mneme.domain import (
    EvidenceRef,
    InvalidRecordError,
    MemoryRecord,
    MemoryPriority,
    MemoryScope,
    MemoryState,
    ScopeGeneration,
)

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
HASH = "a" * 64


def evidence() -> EvidenceRef:
    return EvidenceRef(
        source_id="session:one#event-1",
        session_id="one",
        event_index=1,
        content_hash=HASH,
    )


def record() -> MemoryRecord:
    return MemoryRecord(
        id="note-one",
        scope=MemoryScope.PROJECT,
        scope_id="project-one",
        state=MemoryState.ACTIVE,
        path="notes/one.md",
        revision=1,
        content_hash=HASH,
        evidence_refs=(evidence(),),
        created_at=NOW,
        updated_at=NOW,
    )


def test_record_accepts_valid_domain_values() -> None:
    value = record()

    assert value.scope is MemoryScope.PROJECT
    assert value.state is MemoryState.ACTIVE
    assert value.evidence_refs == (evidence(),)


def test_record_normalizes_evidence_iterables_to_tuple() -> None:
    value = MemoryRecord(
        id="note-one",
        scope=MemoryScope.PROJECT,
        scope_id="project-one",
        state=MemoryState.ACTIVE,
        path="notes/one.md",
        revision=1,
        content_hash=HASH,
        evidence_refs=[evidence()],
        created_at=NOW,
        updated_at=NOW,
    )

    assert isinstance(value.evidence_refs, tuple)


@pytest.mark.parametrize(
    "path",
    ["", ".", "/notes/one.md", "../one.md", "notes/../one.md", "notes\\one.md"],
)
def test_record_rejects_unsafe_paths(path: str) -> None:
    with pytest.raises(InvalidRecordError, match="path"):
        MemoryRecord(
            id="note-one",
            scope=MemoryScope.PROJECT,
            scope_id="project-one",
            state=MemoryState.ACTIVE,
            path=path,
            revision=1,
            content_hash=HASH,
            evidence_refs=(),
            created_at=NOW,
            updated_at=NOW,
        )


def test_record_rejects_naive_datetime() -> None:
    with pytest.raises(InvalidRecordError, match="timezone-aware"):
        MemoryRecord(
            id="note-one",
            scope=MemoryScope.PROJECT,
            scope_id="project-one",
            state=MemoryState.ACTIVE,
            path="notes/one.md",
            revision=1,
            content_hash=HASH,
            evidence_refs=(),
            created_at=datetime(2026, 11, 29),
            updated_at=NOW,
        )


def test_record_rejects_updated_before_created() -> None:
    with pytest.raises(InvalidRecordError, match="updated_at"):
        MemoryRecord(
            id="note-one",
            scope=MemoryScope.PROJECT,
            scope_id="project-one",
            state=MemoryState.ACTIVE,
            path="notes/one.md",
            revision=1,
            content_hash=HASH,
            evidence_refs=(),
            created_at=NOW,
            updated_at=datetime(2026, 11, 28, tzinfo=timezone.utc),
        )


def test_record_rejects_invalid_verified_content_hash() -> None:
    with pytest.raises(InvalidRecordError, match="verified_content_hash"):
        replace(record(), verified_content_hash="not-a-hash")


def test_record_accepts_only_typed_priority_hint() -> None:
    value = replace(record(), priority_hint=MemoryPriority.PINNED)
    assert value.priority_hint is MemoryPriority.PINNED

    with pytest.raises(InvalidRecordError, match="priority_hint"):
        replace(record(), priority_hint="pinned")


def test_evidence_rejects_invalid_hash_and_negative_index() -> None:
    with pytest.raises(InvalidRecordError, match="content_hash"):
        EvidenceRef("source", "session", 0, "not-a-hash")
    with pytest.raises(InvalidRecordError, match="event_index"):
        EvidenceRef("source", "session", -1, HASH)


def test_scope_generation_requires_monotonic_non_negative_value() -> None:
    value = ScopeGeneration(MemoryScope.PROJECT, "project-one", 0, NOW)
    assert value.generation == 0

    with pytest.raises(InvalidRecordError, match="non-negative"):
        ScopeGeneration(MemoryScope.PROJECT, "project-one", -1, NOW)

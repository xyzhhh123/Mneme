from datetime import datetime, timedelta, timezone

import pytest

from mneme.domain import (
    InvalidRecordError,
    InvalidStateTransition,
    MemoryRecord,
    MemoryScope,
    MemoryState,
    RevisionConflict,
    can_transition,
    is_default_visible,
    transition,
)

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=1)
HASH = "b" * 64


def record(state: MemoryState = MemoryState.ACTIVE) -> MemoryRecord:
    return MemoryRecord(
        id="note-one",
        scope=MemoryScope.PROJECT,
        scope_id="project-one",
        state=state,
        path="notes/one.md",
        revision=1,
        content_hash=HASH,
        evidence_refs=(),
        created_at=NOW,
        updated_at=NOW,
    )


def test_active_can_become_stale_and_restore() -> None:
    stale = transition(
        record(),
        MemoryState.STALE,
        expected_revision=1,
        now=LATER,
    )
    restored = transition(
        stale,
        MemoryState.ACTIVE,
        expected_revision=2,
        now=LATER + timedelta(minutes=1),
    )

    assert stale.state is MemoryState.STALE
    assert stale.revision == 2
    assert restored.state is MemoryState.ACTIVE
    assert restored.revision == 3


def test_deleted_is_terminal() -> None:
    deleted = record(MemoryState.DELETED)

    assert not can_transition(MemoryState.DELETED, MemoryState.ACTIVE)
    with pytest.raises(InvalidStateTransition):
        transition(
            deleted,
            MemoryState.ACTIVE,
            expected_revision=1,
            now=LATER,
        )


def test_transition_rejects_stale_revision() -> None:
    with pytest.raises(RevisionConflict):
        transition(
            record(),
            MemoryState.STALE,
            expected_revision=2,
            now=LATER,
        )


def test_transition_requires_timezone_aware_clock() -> None:
    with pytest.raises(InvalidRecordError, match="timezone-aware"):
        transition(
            record(),
            MemoryState.STALE,
            expected_revision=1,
            now=datetime(2026, 11, 29),
        )


def test_only_active_is_default_visible() -> None:
    assert is_default_visible(MemoryState.ACTIVE)
    for state in MemoryState:
        if state is not MemoryState.ACTIVE:
            assert not is_default_visible(state)

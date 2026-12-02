"""Explicit lifecycle rules for memory records."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

from .errors import InvalidRecordError, InvalidStateTransition, RevisionConflict
from .models import MemoryRecord, MemoryState

_ALLOWED_TRANSITIONS: dict[MemoryState, frozenset[MemoryState]] = {
    MemoryState.ACTIVE: frozenset(
        {
            MemoryState.STALE,
            MemoryState.SUPERSEDED,
            MemoryState.ARCHIVED,
            MemoryState.DELETED,
        }
    ),
    MemoryState.STALE: frozenset(
        {
            MemoryState.ACTIVE,
            MemoryState.SUPERSEDED,
            MemoryState.ARCHIVED,
            MemoryState.DELETED,
        }
    ),
    MemoryState.SUPERSEDED: frozenset(
        {
            MemoryState.ACTIVE,
            MemoryState.ARCHIVED,
            MemoryState.DELETED,
        }
    ),
    MemoryState.ARCHIVED: frozenset(
        {
            MemoryState.ACTIVE,
            MemoryState.DELETED,
        }
    ),
    MemoryState.DELETED: frozenset(),
}


def can_transition(current: MemoryState, target: MemoryState) -> bool:
    """Return whether a lifecycle transition is allowed."""

    if not isinstance(current, MemoryState) or not isinstance(target, MemoryState):
        raise InvalidRecordError("states must be MemoryState values")
    return target in _ALLOWED_TRANSITIONS[current]


def is_default_visible(
    value: MemoryRecord | MemoryState,
    *,
    now: datetime | None = None,
) -> bool:
    """Return whether a record enters default search and Bootstrap.

    State-only calls retain the historical active-state check. Record calls also
    exclude expired records and records whose content changed after their last
    explicit verification. Verification is bound to content hash, so metadata
    changes such as rename, validity updates, or lifecycle transitions do not
    invalidate it when the body is unchanged.
    """

    if isinstance(value, MemoryState):
        return value is MemoryState.ACTIVE
    if not isinstance(value, MemoryRecord):
        raise InvalidRecordError("value must be a MemoryRecord or MemoryState")
    if value.state is not MemoryState.ACTIVE:
        return False
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise InvalidRecordError("now must be timezone-aware")
    if value.valid_until is not None and value.valid_until <= moment:
        return False
    if value.verified_content_hash is not None:
        return value.verified_content_hash == value.content_hash
    return value.last_verified_at is None


def transition(
    record: MemoryRecord,
    target: MemoryState,
    *,
    expected_revision: int,
    now: datetime | None = None,
) -> MemoryRecord:
    """Return a transitioned copy while enforcing revision and lifecycle rules."""

    if not isinstance(record, MemoryRecord):
        raise InvalidRecordError("record must be a MemoryRecord")
    if isinstance(expected_revision, bool) or not isinstance(expected_revision, int):
        raise InvalidRecordError("expected_revision must be an integer")
    if expected_revision != record.revision:
        raise RevisionConflict(
            f"record {record.id!r} is at revision {record.revision}, "
            f"not {expected_revision}"
        )
    if not can_transition(record.state, target):
        raise InvalidStateTransition(
            f"record {record.id!r} cannot move from {record.state.value} "
            f"to {target.value}"
        )

    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise InvalidRecordError("now must be timezone-aware")
    if moment < record.updated_at:
        raise InvalidRecordError("now cannot be earlier than the record updated_at")

    return replace(
        record,
        state=target,
        revision=record.revision + 1,
        updated_at=moment,
        superseded_by=None if target is MemoryState.ACTIVE else record.superseded_by,
    )

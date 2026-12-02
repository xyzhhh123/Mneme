"""Small, concrete domain records shared by the memory pipeline."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import PurePosixPath

from .errors import InvalidRecordError

_SHA256_RE = re.compile(r"[0-9a-f]{64}")


class MemoryScope(StrEnum):
    """Ownership boundary for a memory record."""

    GLOBAL = "global"
    PROJECT = "project"
    THREAD = "thread"


class MemoryState(StrEnum):
    """Lifecycle state of a memory record."""

    ACTIVE = "active"
    STALE = "stale"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"
    DELETED = "deleted"


class MemoryRepresentation(StrEnum):
    """Stable logical representation derived from the workspace path."""

    NOTE = "note"
    TOPIC = "topic"
    WIKI = "wiki"
    PLAYBOOK = "playbook"
    INBOX = "inbox"


class MemoryPriority(StrEnum):
    """Explicit Bootstrap priority requested by user or model."""

    USER_EXPLICIT = "user_explicit"
    PINNED = "pinned"


def representation_for_path(path: str) -> MemoryRepresentation:
    """Derive representation kind without storing a second metadata authority."""

    _require_relative_path(path)
    first = PurePosixPath(path).parts[0]
    return {
        "topics": MemoryRepresentation.TOPIC,
        "wiki": MemoryRepresentation.WIKI,
        "playbooks": MemoryRepresentation.PLAYBOOK,
        "inbox": MemoryRepresentation.INBOX,
    }.get(first, MemoryRepresentation.NOTE)


@dataclass(frozen=True, slots=True)
class EvidenceRef:
    """Stable pointer into append-only evidence."""

    source_id: str
    session_id: str
    event_index: int
    content_hash: str

    def __post_init__(self) -> None:
        _require_text(self.source_id, "source_id")
        _require_text(self.session_id, "session_id")
        if isinstance(self.event_index, bool) or not isinstance(self.event_index, int):
            raise InvalidRecordError("event_index must be an integer")
        if self.event_index < 0:
            raise InvalidRecordError("event_index must be non-negative")
        _require_sha256(self.content_hash, "content_hash")


@dataclass(frozen=True, slots=True)
class MemoryRecord:
    """Metadata for one memory note, independent of its storage format."""

    id: str
    scope: MemoryScope
    scope_id: str
    state: MemoryState
    path: str
    revision: int
    content_hash: str
    evidence_refs: tuple[EvidenceRef, ...]
    created_at: datetime
    updated_at: datetime
    valid_until: datetime | None = None
    last_verified_at: datetime | None = None
    verified_content_hash: str | None = None
    priority_hint: MemoryPriority | None = None
    superseded_by: str | None = None

    def __post_init__(self) -> None:
        _require_text(self.id, "id")
        _require_enum(self.scope, MemoryScope, "scope")
        _require_text(self.scope_id, "scope_id")
        _require_enum(self.state, MemoryState, "state")
        _require_relative_path(self.path)
        if isinstance(self.revision, bool) or not isinstance(self.revision, int):
            raise InvalidRecordError("revision must be an integer")
        if self.revision < 1:
            raise InvalidRecordError("revision must be at least 1")
        _require_sha256(self.content_hash, "content_hash")

        refs = tuple(self.evidence_refs)
        if any(not isinstance(ref, EvidenceRef) for ref in refs):
            raise InvalidRecordError("evidence_refs must contain EvidenceRef values")
        object.__setattr__(self, "evidence_refs", refs)

        _require_aware_datetime(self.created_at, "created_at")
        _require_aware_datetime(self.updated_at, "updated_at")
        if self.updated_at < self.created_at:
            raise InvalidRecordError("updated_at cannot be earlier than created_at")
        if self.valid_until is not None:
            _require_aware_datetime(self.valid_until, "valid_until")
        if self.last_verified_at is not None:
            _require_aware_datetime(self.last_verified_at, "last_verified_at")
        if self.verified_content_hash is not None:
            _require_sha256(
                self.verified_content_hash,
                "verified_content_hash",
            )
        if self.priority_hint is not None:
            _require_enum(self.priority_hint, MemoryPriority, "priority_hint")
        if self.superseded_by is not None:
            _require_text(self.superseded_by, "superseded_by")

    @property
    def representation(self) -> MemoryRepresentation:
        return representation_for_path(self.path)


@dataclass(frozen=True, slots=True)
class ScopeGeneration:
    """Monotonic invalidation version for one memory scope."""

    scope: MemoryScope
    scope_id: str
    generation: int
    updated_at: datetime

    def __post_init__(self) -> None:
        _require_enum(self.scope, MemoryScope, "scope")
        _require_text(self.scope_id, "scope_id")
        if isinstance(self.generation, bool) or not isinstance(self.generation, int):
            raise InvalidRecordError("generation must be an integer")
        if self.generation < 0:
            raise InvalidRecordError("generation must be non-negative")
        _require_aware_datetime(self.updated_at, "updated_at")


def _require_text(value: object, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise InvalidRecordError(f"{name} must be a non-empty string")


def _require_sha256(value: object, name: str) -> None:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise InvalidRecordError(f"{name} must be a lowercase SHA-256 hex digest")


def _require_aware_datetime(value: object, name: str) -> None:
    if not isinstance(value, datetime):
        raise InvalidRecordError(f"{name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidRecordError(f"{name} must be timezone-aware")


def _require_enum(value: object, expected: type[StrEnum], name: str) -> None:
    if not isinstance(value, expected):
        raise InvalidRecordError(f"{name} must be a {expected.__name__}")


def _require_relative_path(value: object) -> None:
    if not isinstance(value, str) or not value.strip() or value == ".":
        raise InvalidRecordError("path must be a non-empty relative path")
    if "\\" in value:
        raise InvalidRecordError("path must use forward slashes")
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts:
        raise InvalidRecordError("path must stay inside the memory workspace")

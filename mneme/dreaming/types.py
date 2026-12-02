"""Dreaming observations, candidate notes, and staged patches."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..domain import EvidenceRef, InvalidRecordError


@dataclass(frozen=True, slots=True)
class SessionObservation:
    session_id: str
    evidence_refs: tuple[EvidenceRef, ...]
    events: tuple[dict[str, object], ...]
    transcript: str


@dataclass(frozen=True, slots=True)
class CandidateDraft:
    path: str
    content: str
    evidence_refs: tuple[EvidenceRef, ...]
    note_id: str | None = None

    def __post_init__(self) -> None:
        if not self.path.startswith("notes/"):
            raise InvalidRecordError("candidate note path must be under notes/")
        if not self.content.strip():
            raise InvalidRecordError("candidate note content is required")


class DreamOperationKind(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    RENAME = "rename"
    RESTORE = "restore"
    SUPERSEDE = "supersede"
    ARCHIVE = "archive"
    DELETE = "delete"


@dataclass(frozen=True, slots=True)
class DreamOperation:
    kind: DreamOperationKind
    note_id: str | None = None
    path: str | None = None
    new_path: str | None = None
    superseded_by: str | None = None
    content: str | None = None
    expected_revision: int | None = None
    evidence_refs: tuple[EvidenceRef, ...] = ()
    reason: str = ""
    hard_delete: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.kind, DreamOperationKind):
            raise InvalidRecordError("operation kind is invalid")
        if self.kind is DreamOperationKind.CREATE:
            if not self.path or not self.content:
                raise InvalidRecordError("create requires path and content")
            if self.expected_revision is not None:
                raise InvalidRecordError("create cannot specify expected_revision")
            return
        if not self.note_id:
            raise InvalidRecordError(f"{self.kind.value} requires note_id")
        if self.expected_revision is None or self.expected_revision < 1:
            raise InvalidRecordError(
                f"{self.kind.value} requires a positive expected_revision"
            )
        if self.kind is DreamOperationKind.UPDATE and not self.content:
            raise InvalidRecordError("update requires content")
        if self.kind is DreamOperationKind.RENAME and not self.new_path:
            raise InvalidRecordError("rename requires new_path")
        if self.kind is DreamOperationKind.SUPERSEDE and not self.superseded_by:
            raise InvalidRecordError("supersede requires superseded_by")
        if self.kind is DreamOperationKind.DELETE and not self.reason.strip():
            raise InvalidRecordError("delete requires a reason")


@dataclass(frozen=True, slots=True)
class DreamPatch:
    base_generation: int
    operations: tuple[DreamOperation, ...]

    def __post_init__(self) -> None:
        if self.base_generation < 0:
            raise InvalidRecordError("base_generation must be non-negative")
        if not self.operations:
            raise InvalidRecordError("dream patch requires at least one operation")
        delete_positions = [
            index
            for index, operation in enumerate(self.operations)
            if operation.kind is DreamOperationKind.DELETE
        ]
        if delete_positions and delete_positions[-1] != len(self.operations) - 1:
            raise InvalidRecordError("delete operations must be last")


@dataclass(frozen=True, slots=True)
class DreamApplyResult:
    job_id: str
    generation_before: int
    generation_after: int
    note_ids: tuple[str, ...]

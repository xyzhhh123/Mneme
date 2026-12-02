"""Shared domain types and lifecycle rules for the memory core."""

from .errors import (
    ContentHashMismatch,
    GenerationConflict,
    InvalidRecordError,
    InvalidStateTransition,
    MemoryError,
    RecordNotFound,
    RevisionConflict,
)
from .lifecycle import can_transition, is_default_visible, transition
from .models import (
    EvidenceRef,
    MemoryRecord,
    MemoryPriority,
    MemoryRepresentation,
    MemoryScope,
    MemoryState,
    ScopeGeneration,
    representation_for_path,
)

__all__ = [
    "EvidenceRef",
    "ContentHashMismatch",
    "GenerationConflict",
    "InvalidRecordError",
    "InvalidStateTransition",
    "MemoryError",
    "MemoryRecord",
    "MemoryPriority",
    "MemoryRepresentation",
    "MemoryScope",
    "MemoryState",
    "RecordNotFound",
    "RevisionConflict",
    "ScopeGeneration",
    "can_transition",
    "is_default_visible",
    "representation_for_path",
    "transition",
]

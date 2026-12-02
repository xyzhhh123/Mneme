"""Memory core errors that callers can handle without parsing strings."""


class MemoryError(Exception):
    """Base class for expected memory failures."""


class InvalidRecordError(MemoryError, ValueError):
    """A domain record violates a required invariant."""


class RevisionConflict(MemoryError):
    """A write was based on an outdated record revision."""


class GenerationConflict(MemoryError):
    """A write was based on an outdated scope generation."""


class InvalidStateTransition(MemoryError):
    """A memory record cannot move to the requested lifecycle state."""


class RecordNotFound(MemoryError):
    """A memory record does not exist or is no longer readable."""


class ContentHashMismatch(MemoryError):
    """Stored content no longer matches the record metadata."""

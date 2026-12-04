"""Operational error types shared by semantic indexing and retrieval."""


class SemanticBusy(RuntimeError):
    """A bounded semantic search/build slot is temporarily unavailable."""

    retryable = True


class RetrievalIntegrityError(RuntimeError):
    """Persisted retrieval state violates a required invariant."""

    retryable = False

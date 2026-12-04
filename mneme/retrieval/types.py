"""Retrieval request and result types."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
import re
from typing import Literal

from ..domain import InvalidRecordError, MemoryState

MAX_SESSION_FILTERS = 16
MAX_TIME_FILTER_WINDOW = timedelta(days=366)
_WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:($|/)")


class SearchDomain(StrEnum):
    MEMORY = "memory"
    EVIDENCE = "evidence"


@dataclass(frozen=True, slots=True)
class RouteContribution:
    """Diagnostic provenance for one ranked retrieval route."""

    route: str
    rank: int
    score: float


@dataclass(frozen=True, slots=True)
class RelationContribution:
    """Explain one hierarchy or graph edge that produced a candidate."""

    route: str
    related_to: str
    relation_kind: str
    distance: int = 1
    weight: float | None = None
    lifecycle_filters: tuple[str, ...] = ()

    @property
    def score(self) -> float | None:
        """Backward-compatible alias for the relation weight."""

        return self.weight


@dataclass(frozen=True, slots=True)
class RouteDiagnostic:
    """Operational outcome for one optional retrieval route."""

    route: str
    status: Literal["ok", "empty", "unavailable", "timeout", "busy"]
    message: str = ""
    retryable: bool = False
    error_class: str = ""
    candidate_count: int = 0
    latency_ms: float | None = None
    query_embedding_ms: float | None = None
    backfill_missing: int = 0
    backfill_attempted: int = 0
    backfill_succeeded: int = 0
    backfill_deferred: int = 0
    top_gap: float | None = None
    pending_count: int = 0
    scored_count: int = 0


@dataclass(frozen=True, slots=True)
class SearchRequest:
    query: str
    domain: SearchDomain
    limit: int
    excerpt_chars: int
    cursor: int = 0
    match_mode: Literal["all", "any"] = "all"
    path_prefix: str | None = None
    session_ids: tuple[str, ...] = ()
    parent_source_ids: tuple[str, ...] = ()
    after: datetime | None = None
    before: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.query, str):
            raise InvalidRecordError("query must be a string")
        if not isinstance(self.domain, SearchDomain):
            raise InvalidRecordError("domain must be a SearchDomain")
        if isinstance(self.limit, bool) or not isinstance(self.limit, int):
            raise InvalidRecordError("limit must be an integer")
        if self.limit < 1:
            raise InvalidRecordError("limit must be positive")
        if isinstance(self.excerpt_chars, bool) or not isinstance(
            self.excerpt_chars, int
        ):
            raise InvalidRecordError("excerpt_chars must be an integer")
        if self.excerpt_chars < 1:
            raise InvalidRecordError("excerpt_chars must be positive")
        if isinstance(self.cursor, bool) or not isinstance(self.cursor, int):
            raise InvalidRecordError("cursor must be an integer")
        if self.cursor < 0:
            raise InvalidRecordError("cursor must be non-negative")
        if self.match_mode not in {"all", "any"}:
            raise InvalidRecordError("match_mode must be all or any")
        if self.path_prefix is not None and (
            not isinstance(self.path_prefix, str) or not self.path_prefix.strip()
        ):
            raise InvalidRecordError("path_prefix must be a non-empty string")
        if self.path_prefix is not None:
            normalized = self.path_prefix.replace("\\", "/")
            if (
                normalized.startswith("/")
                or _WINDOWS_ABSOLUTE.match(normalized) is not None
                or ".." in normalized.split("/")
                or normalized in {"", "."}
            ):
                raise InvalidRecordError(
                    "path_prefix must be a workspace-relative path"
                )
        if any(not isinstance(item, str) or not item for item in self.session_ids):
            raise InvalidRecordError("session_ids must contain non-empty strings")
        if len(self.session_ids) > MAX_SESSION_FILTERS:
            raise InvalidRecordError(
                f"session_ids may contain at most {MAX_SESSION_FILTERS} values"
            )
        if any(
            not isinstance(item, str) or not item
            for item in self.parent_source_ids
        ):
            raise InvalidRecordError(
                "parent_source_ids must contain non-empty strings"
            )
        if len(self.parent_source_ids) > 64:
            raise InvalidRecordError("parent_source_ids may contain at most 64 values")
        if self.domain is SearchDomain.MEMORY and self.session_ids:
            raise InvalidRecordError("session_ids are not valid for memory search")
        if self.domain is SearchDomain.MEMORY and self.parent_source_ids:
            raise InvalidRecordError(
                "parent_source_ids are only valid for evidence search"
            )
        if self.domain is SearchDomain.EVIDENCE and self.path_prefix is not None:
            raise InvalidRecordError("path_prefix is not valid for evidence search")
        for value in (self.after, self.before):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise InvalidRecordError("time filters must be timezone-aware")
        if self.after is not None and self.before is not None and self.after > self.before:
            raise InvalidRecordError("after cannot be later than before")
        if (self.after is None) != (self.before is None):
            raise InvalidRecordError("after and before must be provided together")
        if (
            self.after is not None
            and self.before is not None
            and self.before - self.after > MAX_TIME_FILTER_WINDOW
        ):
            raise InvalidRecordError("time filter window is too large")


@dataclass(frozen=True, slots=True)
class SearchHit:
    domain: SearchDomain
    source_id: str
    excerpt: str
    score: float
    content_hash: str
    note_id: str | None = None
    path: str | None = None
    line_start: int | None = None
    line_end: int | None = None
    content_start: int | None = None
    content_end: int | None = None
    heading_path: tuple[str, ...] = ()
    session_id: str | None = None
    event_index: int | None = None
    kind: str | None = None
    representation: str | None = None
    state: MemoryState | None = None
    updated_at: datetime | None = None
    valid_until: datetime | None = None
    last_verified_at: datetime | None = None
    priority_hint: str | None = None
    superseded_by: str | None = None
    document_type: str = "event"
    parent_source_id: str | None = None
    element_id: str | None = None
    page_title: str | None = None
    region: str | None = None
    role: str | None = None
    name: str | None = None
    value: str | None = None
    element_order: int | None = None
    state_index: int | None = None
    required: bool | None = None
    readonly: bool | None = None
    disabled: bool | None = None
    routes: tuple[RouteContribution, ...] = ()
    neighbor_of: str | None = None
    neighbor_distance: int | None = None
    rrf_score: float | None = None
    rerank_score: float | None = None
    rerank_applied: bool = False
    related_to: str | None = None
    relation_kind: str | None = None
    relations: tuple[RelationContribution, ...] = ()


@dataclass(frozen=True, slots=True)
class SearchResults:
    """Paged results plus snapshot-budget estimated in object-graph bytes."""

    request: SearchRequest
    hits: tuple[SearchHit, ...]
    next_cursor: int | None = None
    route_diagnostics: tuple[RouteDiagnostic, ...] = ()
    cursor_status: Literal["ok", "stale"] = "ok"
    snapshot_bytes_estimated: int | None = None


@dataclass(frozen=True, slots=True)
class ReadResult:
    domain: SearchDomain
    source_id: str
    content: str
    line_start: int
    line_end: int
    content_hash: str
    truncated: bool

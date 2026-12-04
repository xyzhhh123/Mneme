"""Optional semantic candidate index with content-hash vector caching."""

from __future__ import annotations

import json
import math
import sqlite3
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from array import array
from dataclasses import dataclass
from datetime import datetime, timezone
from contextlib import contextmanager
from typing import Any

from ..ai.embeddings import EmbeddingProvider, EmbeddingUnavailable
from ..domain import InvalidRecordError, MemoryState
from ..storage.hashing import sha256_text
from ..storage.locking import exclusive_lock
from ..retrieval_errors import SemanticBusy
from .builder import MemoryIndex
from .evidence import EvidenceIndex

_SEMANTIC_SCHEMA_VERSION = 1
_SEMANTIC_SCHEMA_VERSION_KEY = "semantic:schema_version"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS semantic_vectors (
    identity TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    vector BLOB NOT NULL,
    PRIMARY KEY (identity, content_hash)
);

CREATE TABLE IF NOT EXISTS semantic_generations (
    key TEXT PRIMARY KEY,
    generation INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS semantic_pending (
    identity TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    reason TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    last_attempt_at TEXT NOT NULL,
    PRIMARY KEY (identity, content_hash)
);
"""


@dataclass(frozen=True, slots=True)
class SemanticDocument:
    domain: str
    source_id: str
    document_type: str
    text: str
    content_hash: str
    text_hash: str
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
    valid_until: datetime | None = None
    last_verified_at: datetime | None = None
    verified_content_hash: str | None = None
    priority_hint: str | None = None
    superseded_by: str | None = None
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
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SemanticCandidate:
    document: SemanticDocument
    score: float


@dataclass(frozen=True, slots=True)
class SemanticSearchStats:
    query_embedding_ms: float = 0.0
    backfill_missing: int = 0
    backfill_attempted: int = 0
    backfill_succeeded: int = 0
    backfill_deferred: int = 0


@dataclass(frozen=True, slots=True)
class SemanticGenerationSnapshot:
    memory: int
    evidence: int
    epoch: int
    schema_version: int


@dataclass(frozen=True, slots=True)
class SemanticBackfillResult:
    completed: int
    failed: dict[str, str]
    deferred: int


@dataclass(slots=True)
class SemanticSpaceIndex:
    """Immutable document view plus its currently cached document vectors."""

    identity: str
    generation: SemanticGenerationSnapshot
    vector_generation: int
    documents: tuple[SemanticDocument, ...]
    vectors: dict[str, tuple[float, ...]]
    estimated_bytes: int
    key: tuple[str, str]
    scope_budget_bytes: int
    build_latency_ms: float | None = None
    lease_count: int = 0
    retired: bool = False


class SemanticSpaceRegistry:
    """Process-wide leased space cache with a hard byte budget."""

    def __init__(self, hard_budget_bytes: int = 256 * 1024 * 1024) -> None:
        self._lock = threading.RLock()
        self._spaces: OrderedDict[tuple[str, str], SemanticSpaceIndex] = (
            OrderedDict()
        )
        self._retired_spaces: dict[int, SemanticSpaceIndex] = {}
        self.hard_budget_bytes = hard_budget_bytes
        self._active_leases = 0
        self._leases_total = 0
        self._retires = 0
        self._evictions = 0

    def configure_budget(self, hard_budget_bytes: int | None) -> None:
        if hard_budget_bytes is None:
            return
        if hard_budget_bytes < 1:
            raise InvalidRecordError("process vector budget must be positive")
        with self._lock:
            self.hard_budget_bytes = hard_budget_bytes
            self._fit_budget(keep=None)

    def get(
        self,
        key: tuple[str, str],
        *,
        generation: SemanticGenerationSnapshot,
        vector_generation: int,
    ) -> SemanticSpaceIndex | None:
        with self._lock:
            space = self._spaces.get(key)
            if (
                space is None
                or space.retired
                or space.generation != generation
                or space.vector_generation != vector_generation
            ):
                return None
            self._spaces.move_to_end(key)
            space.lease_count += 1
            self._active_leases += 1
            self._leases_total += 1
            return space

    def put(
        self,
        space: SemanticSpaceIndex,
        *,
        cacheable: bool,
    ) -> bool:
        with self._lock:
            previous = self._spaces.pop(space.key, None)
            if previous is not None and previous is not space:
                previous.retired = True
                self._retires += 1
                if previous.lease_count > 0:
                    self._retired_spaces[id(previous)] = previous
            if not cacheable or space.estimated_bytes > self.hard_budget_bytes:
                space.retired = True
                self._evictions += 1
                self._retired_spaces[id(space)] = space
                if space.lease_count > 0:
                    self._active_leases += 1
                    self._leases_total += 1
                self._fit_budget(keep=None)
                return False
            self._spaces[space.key] = space
            self._spaces.move_to_end(space.key)
            if space.lease_count > 0:
                self._active_leases += 1
                self._leases_total += 1
            self._fit_budget(keep=space.key)
            return self._spaces.get(space.key) is space

    def release(self, space: SemanticSpaceIndex) -> None:
        with self._lock:
            space.lease_count = max(0, space.lease_count - 1)
            self._active_leases = max(0, self._active_leases - 1)
            if (
                space.retired
                and space.lease_count == 0
                and self._spaces.get(space.key) is space
            ):
                self._spaces.pop(space.key, None)
            if space.retired and space.lease_count == 0:
                self._retired_spaces.pop(id(space), None)
            self._fit_budget(keep=None)

    def rebalance(self) -> None:
        with self._lock:
            self._fit_budget(keep=None)

    def retire(self, space: SemanticSpaceIndex) -> None:
        with self._lock:
            space.retired = True
            self._retires += 1
            if self._spaces.get(space.key) is space:
                self._spaces.pop(space.key, None)
            if space.lease_count > 0:
                self._retired_spaces[id(space)] = space

    def status(self) -> dict[str, object]:
        with self._lock:
            all_spaces = (
                *self._spaces.values(),
                *self._retired_spaces.values(),
            )
            return {
                "spaces": len(all_spaces),
                "active_spaces": len(self._spaces),
                "retired_spaces": len(self._retired_spaces),
                "bytes": sum(space.estimated_bytes for space in all_spaces),
                "hard_budget_bytes": self.hard_budget_bytes,
                "leases": self._active_leases,
                "leases_total": self._leases_total,
                "retires": self._retires,
                "evictions": self._evictions,
            }

    def _fit_budget(self, *, keep: tuple[str, str] | None) -> None:
        for retired_id, retired in tuple(self._retired_spaces.items()):
            if retired.lease_count == 0:
                self._retired_spaces.pop(retired_id, None)
        total = sum(
            space.estimated_bytes
            for space in (
                *self._spaces.values(),
                *self._retired_spaces.values(),
            )
        )
        for key, space in tuple(self._spaces.items()):
            if total <= self.hard_budget_bytes:
                break
            if key == keep or space.lease_count > 0:
                continue
            self._spaces.pop(key, None)
            space.retired = True
            total -= space.estimated_bytes
            self._evictions += 1


_PROCESS_SPACE_REGISTRY = SemanticSpaceRegistry()


@dataclass(frozen=True, slots=True)
class PrebuildStatus:
    running: bool
    rerun_requested: bool
    last_error: str
    started_at: str | None
    finished_at: str | None


class SemanticPrebuildCoordinator:
    """Single-flight background prebuild shared by all memory write paths."""

    def __init__(self, semantic_index: Any) -> None:
        self.semantic_index = semantic_index
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._last_error = ""
        self._started_at: str | None = None
        self._finished_at: str | None = None
        self._rerun_requested = False

    def schedule(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                self._rerun_requested = True
                return False
            self._last_error = ""
            self._rerun_requested = False
            self._started_at = datetime.now(timezone.utc).isoformat()
            self._finished_at = None
            worker = threading.Thread(
                target=self._run,
                name="mneme-semantic-prebuild",
                daemon=True,
            )
            self._thread = worker
            worker.start()
            return True

    def _run(self) -> None:
        while True:
            try:
                self.semantic_index.prebuild_documents()
            except Exception as exc:
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"[:300]
            with self._lock:
                if self._rerun_requested:
                    self._rerun_requested = False
                    self._started_at = datetime.now(timezone.utc).isoformat()
                    continue
                self._finished_at = datetime.now(timezone.utc).isoformat()
                self._thread = None
                return

    def status(self) -> PrebuildStatus:
        with self._lock:
            return PrebuildStatus(
                running=(
                    self._thread is not None and self._thread.is_alive()
                ),
                rerun_requested=self._rerun_requested,
                last_error=self._last_error,
                started_at=self._started_at,
                finished_at=self._finished_at,
            )


class SemanticIndex:
    """Content-hash vector cache plus a generation-aware semantic document view."""

    def __init__(
        self,
        *,
        workspace: Any,
        store: Any,
        memory_index: MemoryIndex,
        evidence_index: EvidenceIndex,
        provider: EmbeddingProvider,
        max_documents: int = 100_000,
        max_chars_per_document: int = 4_000,
        batch_size: int = 32,
        max_concurrency: int = 4,
        max_vector_bytes: int = 64 * 1024 * 1024,
        process_vector_budget_bytes: int = 256 * 1024 * 1024,
        prebuild_on_write: bool = True,
        kept_index_enabled: bool = True,
    ) -> None:
        if not isinstance(max_documents, int) or isinstance(max_documents, bool) or max_documents < 1:
            raise InvalidRecordError("max_documents must be positive")
        if (
            not isinstance(max_chars_per_document, int)
            or isinstance(max_chars_per_document, bool)
            or max_chars_per_document < 1
        ):
            raise InvalidRecordError("max_chars_per_document must be positive")
        if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
            raise InvalidRecordError("batch_size must be positive")
        if (
            not isinstance(max_vector_bytes, int)
            or isinstance(max_vector_bytes, bool)
            or max_vector_bytes < 1
        ):
            raise InvalidRecordError("max_vector_bytes must be positive")
        self.workspace = workspace
        self.store = store
        self.memory_index = memory_index
        self.evidence_index = evidence_index
        self.provider = provider
        self.max_documents = max_documents
        self.max_chars_per_document = max_chars_per_document
        self.batch_size = batch_size
        self.max_vector_bytes = max_vector_bytes
        if process_vector_budget_bytes < 1:
            raise InvalidRecordError(
                "process_vector_budget_bytes must be positive"
            )
        self.process_vector_budget_bytes = process_vector_budget_bytes
        self.space_registry = _PROCESS_SPACE_REGISTRY
        self.space_registry.configure_budget(process_vector_budget_bytes)
        self.max_concurrency = max(1, max_concurrency)
        self._gate = threading.BoundedSemaphore(self.max_concurrency)
        self._heavy_gate = threading.BoundedSemaphore(self.max_concurrency)
        self._build_gate = threading.BoundedSemaphore(1)
        self._documents: tuple[SemanticDocument, ...] = ()
        self._documents_generation: SemanticGenerationSnapshot | None = None
        self._memory_documents: tuple[SemanticDocument, ...] = ()
        self._memory_documents_key: tuple[int, int, int] | None = None
        self._evidence_documents: tuple[SemanticDocument, ...] = ()
        self._evidence_documents_key: tuple[int, int, int] | None = None
        self._document_space: SemanticSpaceIndex | None = None
        self._space_builds = 0
        self._space_leases = 0
        self._space_retires = 0
        self._space_evictions = 0
        self._lock = threading.Lock()
        self._flights: dict[str, threading.Event] = {}
        self._flight_errors: dict[str, BaseException] = {}
        self._stats_local = threading.local()
        self._space_local = threading.local()
        self._vector_cache: OrderedDict[str, tuple[float, ...]] = OrderedDict()
        self._vector_cache_bytes = 0
        self.prebuild = SemanticPrebuildCoordinator(self)
        self.kept_index_enabled = kept_index_enabled
        if prebuild_on_write and hasattr(self.store, "add_write_listener"):
            self.store.add_write_listener(self.schedule_prebuild)
        self.ensure_schema()

    @property
    def identity(self) -> str:
        return self.provider.identity

    def search(
        self,
        query: str,
        *,
        domain: str,
        limit: int,
        deadline: float,
        backfill_seconds: float = 2.0,
        backfill_max_documents: int = 32,
        path_prefix: str | None = None,
        session_ids: tuple[str, ...] = (),
        after: datetime | None = None,
        before: datetime | None = None,
        now: datetime | None = None,
    ) -> tuple[SemanticCandidate, ...]:
        if not self.kept_index_enabled:
            return self._search_unleased(
                query,
                domain=domain,
                limit=limit,
                deadline=deadline,
                backfill_seconds=backfill_seconds,
                backfill_max_documents=backfill_max_documents,
                path_prefix=path_prefix,
                session_ids=session_ids,
                after=after,
                before=before,
                now=now,
            )
        with self._lease_document_space(deadline=deadline) as space:
            previous = getattr(self._space_local, "space", None)
            self._space_local.space = space
            try:
                return self._search_unleased(
                    query,
                    domain=domain,
                    limit=limit,
                    deadline=deadline,
                    backfill_seconds=backfill_seconds,
                    backfill_max_documents=backfill_max_documents,
                    path_prefix=path_prefix,
                    session_ids=session_ids,
                    after=after,
                    before=before,
                    now=now,
                )
            finally:
                self._space_local.space = previous

    def _search_unleased(
        self,
        query: str,
        *,
        domain: str,
        limit: int,
        deadline: float,
        backfill_seconds: float = 2.0,
        backfill_max_documents: int = 32,
        path_prefix: str | None = None,
        session_ids: tuple[str, ...] = (),
        after: datetime | None = None,
        before: datetime | None = None,
        now: datetime | None = None,
    ) -> tuple[SemanticCandidate, ...]:
        """Return semantic candidates or an empty route on provider failure.

        The caller owns the route diagnostics. Provider failures are intentionally
        represented as an empty semantic route; lexical retrieval remains usable.
        """

        if not isinstance(query, str) or not query.strip():
            return ()
        if domain not in {"memory", "evidence"}:
            raise InvalidRecordError("semantic domain must be memory or evidence")
        if limit < 1:
            raise InvalidRecordError("semantic limit must be positive")
        if backfill_max_documents < 1:
            raise InvalidRecordError("backfill_max_documents must be positive")
        moment = now or datetime.now(timezone.utc)
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise InvalidRecordError("now must be timezone-aware")
        documents = tuple(
            document
            for document in self._current_space_documents()
            if document.domain == domain
            and (
                domain != "memory"
                or (
                    document.state is MemoryState.ACTIVE
                    and (
                        document.valid_until is None
                        or document.valid_until > moment
                    )
                    and (
                        (
                            document.verified_content_hash is not None
                            and document.verified_content_hash
                            == document.content_hash
                        )
                        or (
                            document.verified_content_hash is None
                            and document.last_verified_at is None
                        )
                    )
                )
            )
            and (
                path_prefix is None
                or (document.path is not None and document.path.startswith(path_prefix))
            )
            and (
                not session_ids
                or document.session_id in session_ids
            )
            and (
                after is None
                or (
                    document.updated_at is not None
                    and document.updated_at >= after
                )
            )
            and (
                before is None
                or (
                    document.updated_at is not None
                    and document.updated_at < before
                )
            )
        )
        self._stats_local.stats = SemanticSearchStats()
        if not documents:
            return ()
        texts = tuple(document.text for document in documents)
        query_started = _monotonic()
        query_vector = self._vectors_for_texts(
            (query,),
            deadline=deadline,
            representation="query",
        ).get(sha256_text(query))
        query_embedding_ms = (_monotonic() - query_started) * 1000
        if query_vector is None:
            return ()
        document_identity = self._identity_for("document")
        document_hashes = tuple(document.text_hash for document in documents)
        unique_hashes = tuple(dict.fromkeys(document_hashes))
        existing = self._current_space_vectors(
            unique_hashes,
            identity=document_identity,
        )
        missing = [item for item in unique_hashes if item not in existing]
        attempted = min(len(missing), backfill_max_documents)
        backfill_deadline = min(
            deadline,
            _monotonic() + max(0.001, backfill_seconds),
        )
        vectors = self._vectors_for_texts(
            texts,
            deadline=backfill_deadline,
            representation="document",
            max_backfill=backfill_max_documents,
        )
        self._remember_leased_vectors(vectors)
        succeeded = sum(1 for item in missing[:attempted] if item in vectors)
        self._stats_local.stats = SemanticSearchStats(
            query_embedding_ms=query_embedding_ms,
            backfill_missing=len(missing),
            backfill_attempted=attempted,
            backfill_succeeded=succeeded,
            backfill_deferred=max(0, len(missing) - attempted),
        )
        scored: list[SemanticCandidate] = []
        for document in documents:
            vector = vectors.get(document.text_hash)
            if vector is None:
                continue
            score = _dot(query_vector, vector)
            if score <= 0.0:
                continue
            scored.append(SemanticCandidate(document=document, score=score))
        scored.sort(
            key=lambda item: (
                -item.score,
                item.document.source_id,
                item.document.content_start or 0,
            )
        )
        selected: list[SemanticCandidate] = []
        seen_sources: set[str] = set()
        for candidate in scored:
            if candidate.document.source_id in seen_sources:
                continue
            seen_sources.add(candidate.document.source_id)
            selected.append(candidate)
            if len(selected) >= limit:
                break
        return tuple(selected)

    def search_elements(
        self,
        query: str,
        *,
        parent_source_ids: tuple[str, ...],
        limit: int,
        deadline: float,
        backfill_seconds: float = 2.0,
        backfill_max_documents: int = 32,
        max_documents: int = 128,
    ) -> tuple[SemanticCandidate, ...]:
        """Semantically rank atomic elements only inside selected parent states."""

        if not parent_source_ids:
            return ()
        if limit < 1 or backfill_max_documents < 1 or max_documents < 1:
            raise InvalidRecordError("element semantic limits must be positive")
        documents: list[SemanticDocument] = []
        for parent_source_id in parent_source_ids:
            for element in self.evidence_index.elements_for_parent(parent_source_id):
                if len(documents) >= max_documents:
                    break
                full_text = element.content or element.context
                text = full_text[: self.max_chars_per_document]
                if not text.strip():
                    continue
                documents.append(
                    SemanticDocument(
                        domain="evidence",
                        source_id=element.element_id,
                        document_type="evidence_element",
                        text=text,
                        content_hash=sha256_text(full_text),
                        text_hash=sha256_text(text),
                        session_id=element.session_id,
                        event_index=element.event_index,
                        kind="ui_element",
                        parent_source_id=element.parent_source_id,
                        element_id=element.element_id,
                        page_title=element.page_title,
                        region=element.region,
                        role=element.role,
                        name=element.name,
                        value=element.value,
                        element_order=element.element_order,
                        state_index=element.state_index,
                        required=element.required,
                        readonly=element.readonly,
                        disabled=element.disabled,
                    )
                )
            if len(documents) >= max_documents:
                break
        if not documents:
            return ()
        self._stats_local.stats = SemanticSearchStats()
        query_started = _monotonic()
        query_vector = self._vectors_for_texts(
            (query,),
            deadline=deadline,
            representation="query",
        ).get(sha256_text(query))
        query_embedding_ms = (_monotonic() - query_started) * 1000
        if query_vector is None:
            return ()
        texts = tuple(document.text for document in documents)
        element_identity = self._identity_for("element")
        element_hashes = tuple(
            dict.fromkeys(document.text_hash for document in documents)
        )
        existing = self._read_vectors(
            element_hashes,
            identity=element_identity,
        )
        missing = [item for item in element_hashes if item not in existing]
        attempted = min(len(missing), backfill_max_documents)
        backfill_deadline = min(
            deadline,
            _monotonic() + max(0.001, backfill_seconds),
        )
        vectors = self._vectors_for_texts(
            texts,
            deadline=backfill_deadline,
            representation="element",
            max_backfill=backfill_max_documents,
        )
        succeeded = sum(1 for item in missing[:attempted] if item in vectors)
        scored: list[SemanticCandidate] = []
        for document in documents:
            vector = vectors.get(document.text_hash)
            if vector is None:
                continue
            score = _dot(query_vector, vector)
            if score > 0.0:
                scored.append(
                    SemanticCandidate(document=document, score=score)
                )
        scored.sort(
            key=lambda item: (
                -item.score,
                item.document.source_id,
            )
        )
        self._stats_local.stats = SemanticSearchStats(
            query_embedding_ms=query_embedding_ms,
            backfill_missing=len(missing),
            backfill_attempted=attempted,
            backfill_succeeded=succeeded,
            backfill_deferred=max(0, len(missing) - attempted),
        )
        return tuple(scored[:limit])

    def search_with_stats(
        self,
        query: str,
        **kwargs: object,
    ) -> tuple[tuple[SemanticCandidate, ...], SemanticSearchStats]:
        candidates = self.search(query, **kwargs)
        stats = getattr(self._stats_local, "stats", SemanticSearchStats())
        return candidates, stats

    def search_elements_with_stats(
        self,
        query: str,
        **kwargs: object,
    ) -> tuple[tuple[SemanticCandidate, ...], SemanticSearchStats]:
        candidates = self.search_elements(query, **kwargs)
        stats = getattr(self._stats_local, "stats", SemanticSearchStats())
        return candidates, stats

    def score_texts_with_stats(
        self,
        query: str,
        texts: tuple[str, ...],
        representations: tuple[str, ...],
        *,
        deadline: float,
        max_backfill: int,
    ) -> tuple[tuple[float | None, ...], SemanticSearchStats]:
        """Score already-selected texts with bounded, cached embeddings."""

        if not isinstance(query, str) or not query.strip():
            raise InvalidRecordError("rerank query must be a non-empty string")
        if len(texts) != len(representations):
            raise InvalidRecordError(
                "rerank texts and representations must have equal length"
            )
        if (
            isinstance(max_backfill, bool)
            or not isinstance(max_backfill, int)
            or max_backfill < 0
        ):
            raise InvalidRecordError("rerank max_backfill must be non-negative")
        if any(
            representation not in {"document", "element"}
            for representation in representations
        ):
            raise InvalidRecordError(
                "rerank representation must be document or element"
            )
        if not texts:
            return (), SemanticSearchStats()

        query_started = _monotonic()
        query_vector = self._vectors_for_texts(
            (query,),
            deadline=deadline,
            representation="query",
        ).get(sha256_text(query))
        query_embedding_ms = (_monotonic() - query_started) * 1000
        if query_vector is None:
            return tuple(None for _ in texts), SemanticSearchStats(
                query_embedding_ms=query_embedding_ms
            )

        scores: list[float | None] = [None] * len(texts)
        for representation in ("document", "element"):
            indexes = tuple(
                index
                for index, value in enumerate(representations)
                if value == representation and texts[index].strip()
            )
            if not indexes:
                continue
            selected_texts = tuple(texts[index] for index in indexes)
            vectors = self._vectors_for_texts(
                selected_texts,
                deadline=deadline,
                representation=representation,
                max_backfill=max_backfill,
            )
            for index, text in zip(indexes, selected_texts):
                vector = vectors.get(sha256_text(text))
                if vector is not None:
                    scores[index] = _dot(query_vector, vector)
        return tuple(scores), SemanticSearchStats(
            query_embedding_ms=query_embedding_ms,
        )

    def _ensure_documents(self) -> tuple[SemanticDocument, ...]:
        generation = self.generation_snapshot()
        with self._lock:
            if (
                self._documents_generation == generation
                and self._documents
            ):
                return self._documents
        memory_documents = self._ensure_memory_documents(generation)
        evidence_documents = self._ensure_evidence_documents(generation)
        documents = tuple(
            (memory_documents + evidence_documents)[: self.max_documents]
        )
        with self._lock:
            self._documents = tuple(documents)
            self._documents_generation = generation
        return self._documents

    def _domain_key(
        self,
        generation: int,
        snapshot: SemanticGenerationSnapshot,
    ) -> tuple[int, int, int]:
        return (generation, snapshot.epoch, snapshot.schema_version)

    def _ensure_memory_documents(
        self,
        snapshot: SemanticGenerationSnapshot,
    ) -> tuple[SemanticDocument, ...]:
        key = self._domain_key(snapshot.memory, snapshot)
        with self._lock:
            if key == self._memory_documents_key:
                return self._memory_documents
        documents = tuple(self._read_memory_documents())
        with self._lock:
            self._memory_documents = documents
            self._memory_documents_key = key
        return documents

    def _ensure_evidence_documents(
        self,
        snapshot: SemanticGenerationSnapshot,
    ) -> tuple[SemanticDocument, ...]:
        key = self._domain_key(snapshot.evidence, snapshot)
        with self._lock:
            if key == self._evidence_documents_key:
                return self._evidence_documents
        documents = tuple(self._read_evidence_documents())
        with self._lock:
            self._evidence_documents = documents
            self._evidence_documents_key = key
        return documents

    def generation_snapshot(self) -> SemanticGenerationSnapshot:
        return SemanticGenerationSnapshot(
            memory=self.store.generation().generation,
            evidence=self.evidence_index.evidence_generation(),
            epoch=self._read_generation("semantic:epoch"),
            schema_version=_SEMANTIC_SCHEMA_VERSION,
        )

    def vector_generation(self, representation: str) -> int:
        return self._read_generation(
            f"vectors:{self._identity_for(representation)}"
        )

    def space_status(self) -> dict[str, object]:
        with self._lock:
            space = self._document_space
            return {
                "builds": self._space_builds,
                "leases": self._space_leases,
                "retires": self._space_retires,
                "evictions": self._space_evictions,
                "cached": space is not None,
                "documents": len(space.documents) if space is not None else 0,
                "vectors": len(space.vectors) if space is not None else 0,
                "bytes": space.estimated_bytes if space is not None else 0,
                "lease_count": space.lease_count if space is not None else 0,
                "build_latency_ms": (
                    space.build_latency_ms if space is not None else None
                ),
            }

    @contextmanager
    def _lease_document_space(
        self,
        *,
        deadline: float,
    ):
        acquired = self._heavy_gate.acquire(
            timeout=max(0.001, deadline - _monotonic())
        )
        if not acquired:
            raise SemanticBusy("semantic search gate timed out")
        space: SemanticSpaceIndex | None = None
        try:
            space = self._acquire_document_space(deadline)
            yield space
        finally:
            if space is not None:
                self._release_document_space(space)
            self._heavy_gate.release()

    def _acquire_document_space(
        self,
        deadline: float,
    ) -> SemanticSpaceIndex:
        snapshot = self.generation_snapshot()
        vector_generation = self.vector_generation("document")
        identity = self._identity_for("document")
        space_key = (str(self.workspace.db_path.resolve()), identity)
        cached = self.space_registry.get(
            space_key,
            generation=snapshot,
            vector_generation=vector_generation,
        )
        if cached is not None:
            self._space_leases += 1
            self._document_space = cached
            return cached

        remaining = deadline - _monotonic()
        if remaining <= 0:
            raise SemanticBusy("semantic space build deadline exceeded")
        acquired = self._build_gate.acquire(timeout=max(0.001, remaining))
        if not acquired:
            raise SemanticBusy("semantic space builder is busy")
        build_started = _monotonic()
        try:
            snapshot = self.generation_snapshot()
            vector_generation = self.vector_generation("document")
            cached = self.space_registry.get(
                space_key,
                generation=snapshot,
                vector_generation=vector_generation,
            )
            if cached is not None:
                self._space_leases += 1
                self._document_space = cached
                return cached

            documents = tuple(self._ensure_documents())
            identity = self._identity_for("document")
            hashes = tuple(
                dict.fromkeys(document.text_hash for document in documents)
            )
            vectors = self._read_vectors(hashes, identity=identity)
            estimated_bytes = _space_bytes(documents, vectors)
            space = SemanticSpaceIndex(
                identity=identity,
                generation=snapshot,
                vector_generation=vector_generation,
                documents=documents,
                vectors=vectors,
                estimated_bytes=estimated_bytes,
                key=space_key,
                scope_budget_bytes=self.max_vector_bytes,
                build_latency_ms=(
                    (_monotonic() - build_started) * 1000
                ),
                lease_count=1,
            )

            latest_snapshot = self.generation_snapshot()
            latest_vector_generation = self.vector_generation("document")
            cacheable = (
                estimated_bytes <= self.max_vector_bytes
                and latest_snapshot == snapshot
                and latest_vector_generation == vector_generation
                and deadline > _monotonic()
            )
            kept = self.space_registry.put(space, cacheable=cacheable)
            with self._lock:
                self._space_builds += 1
                self._space_leases += 1
                if not cacheable:
                    space.retired = True
                    self._space_evictions += 1
                else:
                    self._document_space = space if kept else None
            return space
        finally:
            self._build_gate.release()

    def _release_document_space(
        self,
        space: SemanticSpaceIndex,
    ) -> None:
        self.space_registry.release(space)
        with self._lock:
            if (
                self._document_space is space
                and space.retired
                and space.lease_count == 0
            ):
                self._document_space = None

    def _current_space_documents(self) -> tuple[SemanticDocument, ...]:
        space = getattr(self._space_local, "space", None)
        if space is not None:
            return space.documents
        return self._ensure_documents()

    def _current_space_vectors(
        self,
        hashes: tuple[str, ...],
        *,
        identity: str,
    ) -> dict[str, tuple[float, ...]]:
        space = getattr(self._space_local, "space", None)
        if space is None or space.identity != identity:
            return self._read_vectors(hashes, identity=identity)
        return {
            content_hash: space.vectors[content_hash]
            for content_hash in hashes
            if content_hash in space.vectors
        }

    def _remember_leased_vectors(
        self,
        vectors: dict[str, tuple[float, ...]],
    ) -> None:
        if not vectors:
            return
        space = getattr(self._space_local, "space", None)
        if space is None:
            return
        over_scope_budget = False
        with self._lock:
            space.vectors.update(vectors)
            space.estimated_bytes = _space_bytes(
                space.documents,
                space.vectors,
            )
            over_scope_budget = (
                space.estimated_bytes > space.scope_budget_bytes
            )
        if over_scope_budget:
            self.space_registry.retire(space)
            with self._lock:
                self._space_retires += 1
                self._space_evictions += 1
                if self._document_space is space:
                    self._document_space = None
        self.space_registry.rebalance()

    def _read_generation(self, key: str) -> int:
        connection = self._connect()
        try:
            row = connection.execute(
                "SELECT generation FROM semantic_generations WHERE key = ?",
                (key,),
            ).fetchone()
            return int(row["generation"]) if row is not None else 0
        finally:
            connection.close()

    def _read_documents(self) -> list[SemanticDocument]:
        return [
            *self._read_memory_documents(),
            *self._read_evidence_documents(),
        ]

    def _read_memory_documents(self) -> list[SemanticDocument]:
        documents: list[SemanticDocument] = []
        records = {
            record.id: record
            for record in self.store.list_records(states=(MemoryState.ACTIVE,))
        }
        for unit in self.memory_index.units():
            record = records.get(unit.note_id)
            if record is None:
                continue
            text = unit.content[: self.max_chars_per_document]
            if not text.strip():
                continue
            documents.append(
                SemanticDocument(
                    domain="memory",
                    source_id=unit.unit_id,
                    document_type="memory_unit",
                    text=text,
                    content_hash=record.content_hash,
                    text_hash=sha256_text(text),
                    note_id=unit.note_id,
                    path=unit.path,
                    line_start=unit.line_start,
                    line_end=unit.line_end,
                    heading_path=unit.heading_path,
                    representation=unit.representation,
                    state=record.state,
                    valid_until=record.valid_until,
                    last_verified_at=record.last_verified_at,
                    verified_content_hash=record.verified_content_hash,
                    priority_hint=(
                        None
                        if record.priority_hint is None
                        else record.priority_hint.value
                    ),
                    superseded_by=record.superseded_by,
                    updated_at=record.updated_at,
                )
            )
        documents.sort(
            key=lambda item: (item.source_id, item.content_start or 0)
        )
        return documents

    def _read_evidence_documents(self) -> list[SemanticDocument]:
        documents: list[SemanticDocument] = []
        for event in self.evidence_index.documents():
            for text, content_start, content_end in _semantic_text_windows(
                event.content,
                self.max_chars_per_document,
            ):
                if not text.strip():
                    continue
                line_start = event.content.count("\n", 0, content_start) + 1
                line_end = line_start + text.count("\n")
                documents.append(
                    SemanticDocument(
                        domain="evidence",
                        source_id=event.source_id,
                        document_type="evidence_event",
                        text=text,
                        content_hash=event.content_hash,
                        text_hash=sha256_text(text),
                        line_start=line_start,
                        line_end=line_end,
                        content_start=content_start,
                        content_end=content_end,
                        session_id=event.session_id,
                        event_index=event.event_index,
                        kind=event.kind,
                        parent_source_id=event.source_id,
                        updated_at=event.created_at,
                    )
                )
        documents.sort(
            key=lambda item: (item.source_id, item.content_start or 0)
        )
        return documents

    def _vectors_for_texts(
        self,
        texts: tuple[str, ...],
        *,
        deadline: float,
        representation: str,
        max_backfill: int | None = None,
    ) -> dict[str, tuple[float, ...]]:
        identity = self._identity_for(representation)
        hashes = tuple(sha256_text(text) for text in texts)
        unique_hashes = tuple(dict.fromkeys(hashes))
        result = self._read_vectors(unique_hashes, identity=identity)
        missing = [item for item in unique_hashes if item not in result]
        if not missing:
            return result
        if max_backfill is not None:
            missing = missing[:max_backfill]
        text_by_hash = {
            content_hash: text
            for content_hash, text in zip(hashes, texts)
            if content_hash in missing
        }
        owned: list[tuple[str, str, threading.Event]] = []
        waits: list[tuple[str, str, threading.Event]] = []
        with self._lock:
            for content_hash in missing:
                flight_key = f"{identity}:{content_hash}"
                event = self._flights.get(flight_key)
                if event is None:
                    event = threading.Event()
                    self._flights[flight_key] = event
                    self._flight_errors.pop(flight_key, None)
                    owned.append((content_hash, flight_key, event))
                else:
                    waits.append((content_hash, flight_key, event))
        try:
            if owned:
                self._embed_owned(
                    [item[0] for item in owned],
                    text_by_hash,
                    deadline=deadline,
                    identity=identity,
                    representation=representation,
                )
        except BaseException as exc:
            with self._lock:
                for _, flight_key, event in owned:
                    self._flight_errors[flight_key] = exc
                    self._flights.pop(flight_key, None)
                    event.set()
            raise
        with self._lock:
            for _, flight_key, event in owned:
                self._flights.pop(flight_key, None)
                self._flight_errors.pop(flight_key, None)
                event.set()
        for _, flight_key, event in waits:
            remaining = deadline - _monotonic()
            if remaining <= 0 or not event.wait(remaining):
                raise EmbeddingUnavailable("semantic vector wait deadline exceeded")
            error = self._flight_errors.get(flight_key)
            if error is not None:
                raise EmbeddingUnavailable("semantic vector owner failed") from error
        return self._read_vectors(unique_hashes, identity=identity)

    def _identity_for(self, representation: str) -> str:
        if representation not in {"query", "document", "element"}:
            raise InvalidRecordError(
                "semantic representation must be query, document, or element"
            )
        return f"{self.identity}:{representation}"

    def _embed_owned(
        self,
        hashes: list[str],
        text_by_hash: dict[str, str],
        *,
        deadline: float,
        identity: str,
        representation: str,
    ) -> None:
        remaining = deadline - _monotonic()
        if remaining <= 0:
            raise EmbeddingUnavailable("semantic vector deadline exceeded")
        texts = tuple(text_by_hash[item] for item in hashes)
        batches = [
            (
                hashes[start : start + self.batch_size],
                texts[start : start + self.batch_size],
            )
            for start in range(0, len(texts), self.batch_size)
        ]

        def embed_batch(
            chunk_hashes: list[str],
            chunk_texts: tuple[str, ...],
        ) -> tuple[list[str], tuple[tuple[float, ...], ...]]:
            remaining = deadline - _monotonic()
            if remaining <= 0:
                raise EmbeddingUnavailable("semantic embed deadline exceeded")
            acquired = self._gate.acquire(timeout=max(0.001, remaining))
            if not acquired:
                raise SemanticBusy(
                    "semantic embed concurrency gate timed out"
                )
            try:
                if representation == "query" and hasattr(
                    self.provider,
                    "embed_query",
                ):
                    chunk_vectors = (
                        self.provider.embed_query(
                            chunk_texts[0],
                            timeout_seconds=max(0.001, remaining),
                        ),
                    )
                elif representation in {"document", "element"} and hasattr(
                    self.provider,
                    "embed_documents",
                ):
                    chunk_vectors = self.provider.embed_documents(
                        chunk_texts,
                        timeout_seconds=max(0.001, remaining),
                    )
                else:
                    chunk_vectors = self.provider.embed(
                        chunk_texts,
                        timeout_seconds=max(0.001, remaining),
                    )
                if len(chunk_vectors) != len(chunk_texts):
                    raise EmbeddingUnavailable(
                        "semantic provider returned the wrong chunk vector count"
                    )
                return chunk_hashes, chunk_vectors
            finally:
                self._gate.release()

        errors: list[BaseException] = []
        completed_hashes: set[str] = set()
        with ThreadPoolExecutor(
            max_workers=min(self.max_concurrency, max(1, len(batches))),
            thread_name_prefix="mneme-embed",
        ) as executor:
            futures = [
                executor.submit(embed_batch, chunk_hashes, chunk_texts)
                for chunk_hashes, chunk_texts in batches
            ]
            for future in as_completed(futures):
                try:
                    chunk_hashes, chunk_vectors = future.result()
                except BaseException as exc:
                    errors.append(exc)
                    continue
                chunk_rows = [
                    (
                        identity,
                        content_hash,
                        self.provider.dimensions,
                        array("f", vector).tobytes(),
                    )
                    for content_hash, vector in zip(chunk_hashes, chunk_vectors)
                ]
                self._write_vectors(chunk_rows)
                self._clear_pending(chunk_hashes, identity)
                completed_hashes.update(chunk_hashes)
        if errors:
            first = errors[0]
            failed_hashes = [
                content_hash
                for batch_hashes, _ in batches
                for content_hash in batch_hashes
                if content_hash not in completed_hashes
            ]
            if failed_hashes:
                self._record_pending(failed_hashes, str(first), identity)
            if isinstance(first, EmbeddingUnavailable):
                raise first
            raise EmbeddingUnavailable(
                f"semantic provider failed: {type(first).__name__}"
            ) from first

    def _read_vectors(
        self,
        hashes: tuple[str, ...],
        *,
        identity: str,
    ) -> dict[str, tuple[float, ...]]:
        if not hashes:
            return {}
        result: dict[str, tuple[float, ...]] = {}
        with self._lock:
            for content_hash in hashes:
                cache_key = f"{identity}:{content_hash}"
                vector = self._vector_cache.get(cache_key)
                if vector is not None:
                    self._vector_cache.move_to_end(cache_key)
                    result[content_hash] = vector
        missing = tuple(item for item in hashes if item not in result)
        if not missing:
            return result
        connection = self._connect()
        try:
            placeholders = ",".join("?" for _ in missing)
            rows = connection.execute(
                "SELECT content_hash, vector FROM semantic_vectors "
                f"WHERE identity = ? AND content_hash IN ({placeholders})",
                (identity, *missing),
            ).fetchall()
        finally:
            connection.close()
        for row in rows:
            result[row["content_hash"]] = tuple(array("f", row["vector"]))
        self._remember_vectors(
            {
                content_hash: vector
                for content_hash, vector in result.items()
                if f"{identity}:{content_hash}" not in self._vector_cache
            },
            identity=identity,
        )
        return result

    def _write_vectors(
        self,
        rows: list[tuple[str, str, int, bytes]],
    ) -> None:
        if not rows:
            return
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                connection.executemany(
                    "INSERT OR IGNORE INTO semantic_vectors "
                    "(identity, content_hash, dimensions, vector) "
                    "VALUES (?, ?, ?, ?)",
                    rows,
                )
                connection.execute(
                    "INSERT INTO semantic_generations(key, generation) "
                    "VALUES (?, 1) "
                    "ON CONFLICT(key) DO UPDATE SET "
                    "generation = semantic_generations.generation + 1",
                    (f"vectors:{rows[0][0]}",),
                )
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()
        self._remember_vectors(
            {
                content_hash: tuple(array("f", vector))
                for _, content_hash, _, vector in rows
            },
            identity=rows[0][0],
        )

    def _remember_vectors(
        self,
        vectors: dict[str, tuple[float, ...]],
        *,
        identity: str,
    ) -> None:
        if not vectors:
            return
        with self._lock:
            for content_hash, vector in vectors.items():
                cache_key = f"{identity}:{content_hash}"
                existing = self._vector_cache.pop(cache_key, None)
                if existing is not None:
                    self._vector_cache_bytes -= _vector_bytes(existing)
                self._vector_cache[cache_key] = vector
                self._vector_cache_bytes += _vector_bytes(vector)
            while (
                self._vector_cache_bytes > self.max_vector_bytes
                and self._vector_cache
            ):
                _, evicted = self._vector_cache.popitem(last=False)
                self._vector_cache_bytes -= _vector_bytes(evicted)

    def pending_count(self, *, current_identity: bool = False) -> int:
        connection = self._connect()
        try:
            if current_identity:
                row = connection.execute(
                    "SELECT COUNT(*) FROM semantic_pending "
                    "WHERE identity LIKE ?",
                    (f"{self.identity}:%",),
                ).fetchone()
            else:
                row = connection.execute(
                    "SELECT COUNT(*) FROM semantic_pending",
                ).fetchone()
            return int(row[0]) if row is not None else 0
        finally:
            connection.close()

    def pending_hashes(self) -> tuple[str, ...]:
        connection = self._connect()
        try:
            rows = connection.execute(
                "SELECT content_hash FROM semantic_pending ORDER BY content_hash",
            ).fetchall()
            return tuple(str(row["content_hash"]) for row in rows)
        finally:
            connection.close()

    def pending_details(
        self,
        *,
        limit: int = 100,
        current_identity: bool = False,
    ) -> tuple[dict[str, object], ...]:
        if limit < 1:
            raise InvalidRecordError("pending limit must be positive")
        connection = self._connect()
        try:
            if current_identity:
                rows = connection.execute(
                    "SELECT identity, content_hash, reason, attempts, "
                    "last_attempt_at FROM semantic_pending "
                    "WHERE identity LIKE ? "
                    "ORDER BY last_attempt_at DESC, content_hash LIMIT ?",
                    (f"{self.identity}:%", limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT identity, content_hash, reason, attempts, "
                    "last_attempt_at FROM semantic_pending "
                    "ORDER BY last_attempt_at DESC, content_hash LIMIT ?",
                    (limit,),
                ).fetchall()
            return tuple(
                {
                    "identity": row["identity"],
                    "content_hash": row["content_hash"],
                    "reason": row["reason"],
                    "attempts": row["attempts"],
                    "last_attempt_at": row["last_attempt_at"],
                }
                for row in rows
            )
        finally:
            connection.close()

    def missing_document_hashes(self) -> tuple[str, ...]:
        documents = self._ensure_documents()
        hashes = tuple(
            dict.fromkeys(document.text_hash for document in documents)
        )
        existing = self._read_vectors(
            hashes,
            identity=self._identity_for("document"),
        )
        return tuple(
            sorted(content_hash for content_hash in hashes if content_hash not in existing)
        )

    def backfill_documents(
        self,
        *,
        batch_size: int = 32,
        deadline_seconds: float = 300.0,
    ) -> int:
        return self.backfill_documents_with_report(
            batch_size=batch_size,
            deadline_seconds=deadline_seconds,
        ).completed

    def backfill_documents_with_report(
        self,
        *,
        batch_size: int = 32,
        deadline_seconds: float = 300.0,
    ) -> SemanticBackfillResult:
        if (
            isinstance(batch_size, bool)
            or not isinstance(batch_size, int)
            or batch_size < 1
        ):
            raise InvalidRecordError("backfill batch_size must be positive")
        if (
            isinstance(deadline_seconds, bool)
            or not isinstance(deadline_seconds, (int, float))
            or deadline_seconds <= 0
        ):
            raise InvalidRecordError("backfill deadline_seconds must be positive")
        missing = set(self.missing_document_hashes())
        if not missing:
            return SemanticBackfillResult(0, {}, 0)
        text_by_hash: dict[str, str] = {}
        for document in self._ensure_documents():
            if document.text_hash in missing:
                text_by_hash.setdefault(document.text_hash, document.text)
        deadline = _monotonic() + deadline_seconds
        completed = 0
        failed: dict[str, str] = {}
        deferred = 0
        hashes = tuple(text_by_hash)
        for start in range(0, len(hashes), batch_size):
            remaining = deadline - _monotonic()
            if remaining <= 0:
                deferred = len(hashes) - start
                break
            batch = hashes[start : start + batch_size]
            try:
                vectors = self._vectors_for_texts(
                    tuple(text_by_hash[content_hash] for content_hash in batch),
                    deadline=min(deadline, _monotonic() + remaining),
                    representation="document",
                    max_backfill=batch_size,
                )
            except SemanticBusy as exc:
                deferred = len(hashes) - start
                failed.update(
                    {
                        content_hash: f"SemanticBusy: {exc}"
                        for content_hash in batch
                    }
                )
                break
            except EmbeddingUnavailable as exc:
                failed.update(
                    {
                        content_hash: f"EmbeddingUnavailable: {exc}"
                        for content_hash in batch
                    }
                )
                continue
            completed += sum(1 for content_hash in batch if content_hash in vectors)
            failed.update(
                {
                    content_hash: "vector missing after embedding"
                    for content_hash in batch
                    if content_hash not in vectors
                }
            )
        return SemanticBackfillResult(completed, failed, deferred)

    def prebuild_documents(
        self,
        *,
        deadline: float | None = None,
    ) -> int:
        """Embed the current document view explicitly, outside query handling."""

        documents = self._ensure_documents()
        if not documents:
            return 0
        target = (
            deadline
            if deadline is not None
            else _monotonic() + 3600.0
        )
        vectors = self._vectors_for_texts(
            tuple(document.text for document in documents),
            deadline=target,
            representation="document",
        )
        self._clear_pending(
            sorted({document.text_hash for document in documents}),
            self._identity_for("document"),
        )
        return len(vectors)

    def schedule_prebuild(self) -> bool:
        return self.prebuild.schedule()

    def prebuild_status(self) -> PrebuildStatus:
        return self.prebuild.status()

    def _record_pending(
        self,
        hashes: list[str],
        reason: str,
        identity: str,
    ) -> None:
        if not hashes:
            return
        now = datetime.now(timezone.utc).isoformat()
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                for content_hash in hashes:
                    connection.execute(
                        "INSERT INTO semantic_pending "
                        "(identity, content_hash, reason, attempts, last_attempt_at) "
                        "VALUES (?, ?, ?, 1, ?) "
                        "ON CONFLICT(identity, content_hash) DO UPDATE SET "
                        "reason = excluded.reason, "
                        "attempts = semantic_pending.attempts + 1, "
                        "last_attempt_at = excluded.last_attempt_at",
                        (
                            identity,
                            content_hash,
                            reason[:300],
                            now,
                        ),
                    )
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()

    def _clear_pending(self, hashes: list[str], identity: str) -> None:
        if not hashes:
            return
        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute("BEGIN IMMEDIATE")
                unique = list(dict.fromkeys(hashes))
                for start in range(0, len(unique), 900):
                    chunk = unique[start : start + 900]
                    placeholders = ",".join("?" for _ in chunk)
                    connection.execute(
                        "DELETE FROM semantic_pending "
                        f"WHERE identity = ? AND content_hash IN ({placeholders})",
                        (identity, *chunk),
                    )
                connection.commit()
            except Exception:
                if connection.in_transaction:
                    connection.rollback()
                raise
            finally:
                connection.close()

    def ensure_schema(self) -> None:
        """Apply idempotent semantic-index schema migrations."""

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.executescript(_SCHEMA)
                row = connection.execute(
                    "SELECT generation FROM semantic_generations WHERE key = ?",
                    (_SEMANTIC_SCHEMA_VERSION_KEY,),
                ).fetchone()
                if row is None:
                    connection.execute(
                        "INSERT INTO semantic_generations(key, generation) "
                        "VALUES (?, ?)",
                        (_SEMANTIC_SCHEMA_VERSION_KEY, _SEMANTIC_SCHEMA_VERSION),
                    )
                    connection.execute(
                        "INSERT OR IGNORE INTO semantic_generations(key, generation) "
                        "VALUES ('semantic:epoch', 0)"
                    )
                elif int(row["generation"]) != _SEMANTIC_SCHEMA_VERSION:
                    connection.execute(
                        "UPDATE semantic_generations SET generation = ? "
                        "WHERE key = ?",
                        (_SEMANTIC_SCHEMA_VERSION, _SEMANTIC_SCHEMA_VERSION_KEY),
                    )
                    connection.execute(
                        "INSERT INTO semantic_generations(key, generation) "
                        "VALUES ('semantic:epoch', 1) "
                        "ON CONFLICT(key) DO UPDATE SET generation = "
                        "semantic_generations.generation + 1"
                    )
            finally:
                connection.close()

    def bump_epoch(self) -> int:
        """Invalidate all semantic document/space snapshots."""

        with exclusive_lock(self.workspace.lock_path):
            connection = self._connect()
            try:
                connection.execute(
                    "INSERT INTO semantic_generations(key, generation) "
                    "VALUES ('semantic:epoch', 1) "
                    "ON CONFLICT(key) DO UPDATE SET generation = "
                    "semantic_generations.generation + 1"
                )
                row = connection.execute(
                    "SELECT generation FROM semantic_generations "
                    "WHERE key = 'semantic:epoch'"
                ).fetchone()
                epoch = int(row["generation"]) if row is not None else 0
            finally:
                connection.close()
        self._invalidate_document_caches()
        return epoch

    def _invalidate_document_caches(self) -> None:
        with self._lock:
            self._documents = ()
            self._documents_generation = None
            self._memory_documents = ()
            self._memory_documents_key = None
            self._evidence_documents = ()
            self._evidence_documents_key = None
            if self._document_space is not None:
                self._document_space.retired = True
                self._document_space = None

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.workspace.db_path,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


_MAX_EVIDENCE_SEMANTIC_CHUNKS = 16


def _semantic_text_windows(
    text: str,
    max_chars: int,
) -> tuple[tuple[str, int, int], ...]:
    """Split long evidence into bounded overlapping windows."""

    if len(text) <= max_chars:
        return ((text, 0, len(text)),)

    prefix = _semantic_context_prefix(text, max(80, max_chars // 5))
    overlap = min(400, max(1, max_chars // 8))
    windows: list[tuple[str, int, int]] = []
    start = 0
    while start < len(text) and len(windows) < _MAX_EVIDENCE_SEMANTIC_CHUNKS:
        body_limit = max_chars if not prefix or start == 0 else max_chars - len(prefix) - 2
        if body_limit < 1:
            body_limit = max_chars
        end = min(len(text), start + body_limit)
        if end < len(text):
            line_break = text.rfind(
                "\n",
                start + max(1, body_limit // 2),
                end,
            )
            if line_break > start:
                end = line_break + 1
        body = text[start:end]
        chunk = body if not prefix or start == 0 else f"{prefix}\n{body}"
        windows.append((chunk, start, end))
        if end >= len(text):
            break
        next_start = max(start + 1, end - overlap)
        newline = text.find("\n", next_start, min(end, next_start + 256))
        start = newline + 1 if newline >= 0 else next_start

    if windows and windows[-1][2] < len(text):
        start = max(0, len(text) - max_chars)
        tail = text[start:]
        if tail and windows[-1][2] < len(text):
            windows[-1] = (tail, start, len(text))
    return tuple(windows)


def _semantic_context_prefix(text: str, max_chars: int) -> str:
    lines = [line for line in text.splitlines() if line.strip()][:3]
    prefix = "\n".join(lines)
    if len(prefix) <= max_chars:
        return prefix
    cut = prefix.rfind("\n", 0, max_chars)
    return prefix[: cut if cut > 0 else max_chars].rstrip()


def _dot(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    if len(left) != len(right):
        return -1.0
    return math.fsum(a * b for a, b in zip(left, right))


def _vector_bytes(vector: tuple[float, ...]) -> int:
    return len(vector) * 4


def _space_bytes(
    documents: tuple[SemanticDocument, ...],
    vectors: dict[str, tuple[float, ...]],
) -> int:
    return (
        sum(_vector_bytes(vector) for vector in vectors.values())
        + len(vectors) * 64
        + len(documents) * 256
    )


from time import monotonic as _monotonic

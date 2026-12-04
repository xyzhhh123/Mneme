"""Concrete lexical retrieval over memory units and evidence events."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import datetime, timezone
from threading import RLock

from ..domain import (
    EvidenceRef,
    InvalidRecordError,
    MemoryRecord,
    MemoryState,
    RecordNotFound,
    is_default_visible,
)
from ..ai.embeddings import EmbeddingUnavailable
from ..index import (
    AccessibilityElement,
    EvidenceDocument,
    EvidenceIndex,
    IndexedUnit,
    MemoryIndex,
    MemoryRelation,
    SemanticIndex,
)
from ..storage import EvidenceLog, MemoryStore
from ..storage.hashing import sha256_text
from ..storage.locking import exclusive_lock
from ..retrieval_errors import RetrievalIntegrityError, SemanticBusy
from .query import build_fts_query, make_excerpt, query_terms
from .policy import RetrievalPolicy
from .rerank import (
    CandidateReranker,
    RerankCandidate,
    SemanticCandidateReranker,
    apply_rerank_scores,
)
from .types import (
    ReadResult,
    RelationContribution,
    RouteDiagnostic,
    RouteContribution,
    SearchDomain,
    SearchHit,
    SearchRequest,
    SearchResults,
)

_CJK = re.compile(r"[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_CURSOR_BASE = 10_000


@dataclass(slots=True)
class _SearchSnapshot:
    token: int
    signature: tuple[object, ...]
    rows: tuple[SearchHit, ...]
    diagnostics: tuple[RouteDiagnostic, ...]
    expires_at: float
    estimated_bytes: int


class RetrievalService:
    """Search source Index and read exact source content."""

    def __init__(
        self,
        store: MemoryStore,
        index: MemoryIndex,
        evidence_index: EvidenceIndex,
        semantic_index: SemanticIndex | None = None,
        policy: RetrievalPolicy | None = None,
        clock: Callable[[], datetime] | None = None,
        reranker: CandidateReranker | None = None,
        cursor_snapshot_ttl_seconds: float = 300.0,
        cursor_snapshot_limit: int = 128,
        cursor_snapshot_bytes_limit: int = 8 * 1024 * 1024,
    ) -> None:
        self.store = store
        self.index = index
        self.evidence_index = evidence_index
        self.semantic_index = semantic_index
        self.policy = policy or RetrievalPolicy()
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        if cursor_snapshot_ttl_seconds <= 0:
            raise InvalidRecordError(
                "cursor_snapshot_ttl_seconds must be positive"
            )
        if cursor_snapshot_limit < 1:
            raise InvalidRecordError(
                "cursor_snapshot_limit must be positive"
            )
        if cursor_snapshot_bytes_limit < 1:
            raise InvalidRecordError(
                "cursor_snapshot_bytes_limit must be positive"
            )
        self.cursor_snapshot_ttl_seconds = cursor_snapshot_ttl_seconds
        self.cursor_snapshot_limit = cursor_snapshot_limit
        self.cursor_snapshot_bytes_limit = cursor_snapshot_bytes_limit
        self._cursor_snapshots: dict[int, _SearchSnapshot] = {}
        self._cursor_snapshot_bytes = 0
        self._cursor_tokens = 0
        self._cursor_lock = RLock()
        self.reranker = reranker
        if self.reranker is None and semantic_index is not None:
            self.reranker = SemanticCandidateReranker(semantic_index)

    def search(self, request: SearchRequest) -> SearchResults:
        token, offset = _decode_snapshot_cursor(request.cursor)
        if token is not None:
            return self._search_snapshot(request, token=token, offset=offset)
        with exclusive_lock(self.store.workspace.lock_path):
            now = self._now()
            match_query = build_fts_query(
                request.query,
                match_mode=request.match_mode,
            )
            if request.domain is SearchDomain.MEMORY:
                (
                    hits,
                    next_cursor,
                    diagnostics,
                    snapshot_bytes,
                ) = self._search_memory(
                    request,
                    match_query,
                    now,
                )
            else:
                (
                    hits,
                    next_cursor,
                    diagnostics,
                    snapshot_bytes,
                ) = self._search_evidence(
                    request,
                    match_query,
                    now,
                )
            return SearchResults(
                request=request,
                hits=hits,
                next_cursor=next_cursor,
                route_diagnostics=diagnostics,
                snapshot_bytes_estimated=snapshot_bytes,
            )

    def _search_snapshot(
        self,
        request: SearchRequest,
        *,
        token: int,
        offset: int,
    ) -> SearchResults:
        now = time.monotonic()
        signature = _request_signature(request)
        with self._cursor_lock:
            snapshot = self._cursor_snapshots.get(token)
            if (
                snapshot is None
                or snapshot.expires_at <= now
                or snapshot.signature != signature
            ):
                if snapshot is not None and snapshot.expires_at <= now:
                    self._cursor_snapshot_bytes -= snapshot.estimated_bytes
                    self._cursor_snapshots.pop(token, None)
                return SearchResults(
                    request=request,
                    hits=(),
                    next_cursor=None,
                    route_diagnostics=(
                        RouteDiagnostic(
                            route="cursor",
                            status="unavailable",
                            message="stale or invalid pagination cursor",
                            error_class="StaleCursor",
                        ),
                    ),
                    cursor_status="stale",
                )
            rows = snapshot.rows
            diagnostics = snapshot.diagnostics
        page_end = min(offset + request.limit, len(rows))
        hits = rows[offset:page_end]
        next_cursor = (
            _encode_snapshot_cursor(token, page_end)
            if page_end < len(rows)
            else None
        )
        return SearchResults(
            request=request,
            hits=hits,
            next_cursor=next_cursor,
            route_diagnostics=diagnostics,
            snapshot_bytes_estimated=snapshot.estimated_bytes,
        )

    def read_memory(
        self,
        note_id: str,
        *,
        line_start: int,
        line_end: int,
        max_chars: int,
    ) -> ReadResult:
        if line_start < 1 or line_end < line_start:
            raise InvalidRecordError("line range is invalid")
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
            raise InvalidRecordError("max_chars must be positive")
        with exclusive_lock(self.store.workspace.lock_path):
            now = self._now()
            return self._read_memory_locked(
                note_id,
                line_start=line_start,
                line_end=line_end,
                max_chars=max_chars,
                now=now,
            )

    def _read_memory_locked(
        self,
        note_id: str,
        *,
        line_start: int,
        line_end: int,
        max_chars: int,
        now: datetime,
    ) -> ReadResult:
        record = self.store.get(note_id)
        if record is None or not is_default_visible(record, now=now):
            raise RecordNotFound(f"active memory note {note_id!r} was not found")
        content = self.store.read_note(note_id)
        lines = content.splitlines()
        if line_start > len(lines):
            raise RecordNotFound("requested memory line range starts past end of note")
        actual_end = min(line_end, len(lines))
        selected = "\n".join(lines[line_start - 1 : actual_end])
        truncated = len(selected) > max_chars
        if truncated:
            selected = selected[:max_chars]
        return ReadResult(
            domain=SearchDomain.MEMORY,
            source_id=note_id,
            content=selected,
            line_start=line_start,
            line_end=actual_end,
            content_hash=record.content_hash,
            truncated=truncated,
        )

    def read_evidence(
        self,
        session_id: str,
        event_index: int,
        content_hash: str,
        *,
        max_chars: int,
        content_start: int | None = None,
        content_end: int | None = None,
    ) -> ReadResult:
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
            raise InvalidRecordError("max_chars must be positive")
        if (content_start is None) != (content_end is None):
            raise InvalidRecordError(
                "content_start and content_end must be provided together"
            )
        if content_start is not None and (
            isinstance(content_start, bool)
            or not isinstance(content_start, int)
            or content_start < 0
            or isinstance(content_end, bool)
            or not isinstance(content_end, int)
            or content_end <= content_start
        ):
            raise InvalidRecordError("evidence content range is invalid")
        ref = EvidenceRef(
            source_id=f"session:{session_id}#event-{event_index}",
            session_id=session_id,
            event_index=event_index,
            content_hash=content_hash,
        )
        payload = EvidenceLog(self.store.workspace).read(ref)
        full_content = payload.get("content")
        if not isinstance(full_content, str):
            raise RecordNotFound("evidence content is missing")
        start = 0 if content_start is None else content_start
        end = len(full_content) if content_end is None else content_end
        if start >= len(full_content):
            raise RecordNotFound("evidence content range starts past end of event")
        end = min(end, len(full_content))
        content = full_content[start:end]
        truncated = len(content) > max_chars
        if truncated:
            content = content[:max_chars]
        return ReadResult(
            domain=SearchDomain.EVIDENCE,
            source_id=ref.source_id,
            content=content,
            line_start=full_content.count("\n", 0, start) + 1,
            line_end=full_content.count("\n", 0, start + len(content)) + 1,
            content_hash=ref.content_hash,
            truncated=truncated,
        )

    def read_evidence_element(
        self,
        element_id: str,
        *,
        max_chars: int,
    ) -> ReadResult:
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
            raise InvalidRecordError("max_chars must be positive")
        element = self.evidence_index.element(element_id)
        if element is None:
            raise RecordNotFound(f"evidence element {element_id!r} was not found")
        content = element.context or element.content
        truncated = len(content) > max_chars
        if truncated:
            content = content[:max_chars]
        return ReadResult(
            domain=SearchDomain.EVIDENCE,
            source_id=element.element_id,
            content=content,
            line_start=element.evidence_line_number,
            line_end=element.evidence_line_number,
            content_hash=sha256_text(element.content),
            truncated=truncated,
        )

    def _search_memory(
        self,
        request: SearchRequest,
        match_query: str,
        now: datetime,
    ) -> tuple[
        tuple[SearchHit, ...],
        int | None,
        tuple[RouteDiagnostic, ...],
        int | None,
    ]:
        candidate_limit = self.policy.candidate_limit(
            request.limit,
            request.cursor,
        )
        if self._memory_relation_routes_active():
            candidate_limit = max(
                candidate_limit,
                self.policy.relation_seed_limit,
            )
        lexical_limit = self.policy.budget_for(
            "memory_fts",
            candidate_limit,
        )
        lexical = (
            self._search_memory_lexical(
                request,
                match_query,
                limit=lexical_limit,
                now=now,
            )
            if self.policy.route_enabled("memory_fts")
            else ()
        )
        semantic_limit = self.policy.budget_for(
            "semantic_memory",
            candidate_limit,
        )
        semantic, diagnostics = (
            self._guard_optional_route(
                "semantic_memory",
                lambda: self._semantic_hits(
                    request,
                    domain="memory",
                    limit=semantic_limit,
                    now=now,
                ),
            )
            if self.policy.route_enabled("semantic_memory")
            else ((), ())
        )
        recent, temporal_diagnostics = self._guard_optional_route(
            "memory_recent",
            lambda: self._temporal_hits(
                request,
                route="memory_recent",
                match_query=match_query,
                now=now,
            ),
        )
        base_groups = (lexical, semantic, recent)
        base_fused = self._fuse_ranked_hits(base_groups)
        relation_seed_pool = self._fuse_ranked_hits(
            self._relation_seed_groups(base_groups)
        )
        hierarchy, hierarchy_diagnostics = self._guard_optional_route(
            "memory_hierarchy",
            lambda: self._memory_hierarchy_hits(
                relation_seed_pool,
                request,
                now=now,
            ),
        )
        graph, graph_diagnostics = self._guard_optional_route(
            "memory_graph",
            lambda: self._memory_graph_hits(
                relation_seed_pool,
                request,
                now=now,
            ),
        )
        fused = (
            self._fuse_ranked_hits((*base_groups, hierarchy, graph))
            if hierarchy or graph
            else base_fused
        )
        fused, rerank_diagnostics = self._rerank_if_enabled(fused, request)
        fused = _select_hits(fused, request)
        fused = self._append_neighbors(fused, request, now=now)
        diagnostics = (
            RouteDiagnostic(
                route="memory_fts",
                status="ok" if lexical else "empty",
                candidate_count=len(lexical),
            ),
            *diagnostics,
            *temporal_diagnostics,
            *hierarchy_diagnostics,
            *graph_diagnostics,
            *rerank_diagnostics,
        )
        (
            hits,
            next_cursor,
            diagnostics,
            snapshot_bytes,
        ) = self._page_with_snapshot(
            fused,
            request,
            diagnostics,
        )
        return hits, next_cursor, diagnostics, snapshot_bytes

    def _memory_hierarchy_hits(
        self,
        coarse: tuple[SearchHit, ...],
        request: SearchRequest,
        *,
        now: datetime,
    ) -> tuple[tuple[SearchHit, ...], tuple[RouteDiagnostic, ...]]:
        if (
            not self.policy.hierarchy_enabled
            or not self.policy.route_enabled("memory_hierarchy")
        ):
            return (), ()
        started = time.perf_counter()
        limit = self.policy.budget_for(
            "memory_hierarchy",
            self.policy.hierarchy_route_limit,
        )
        ranked: list[
            tuple[
                int,
                int,
                int,
                SearchHit,
                IndexedUnit,
                MemoryRecord,
                str,
                float,
                int,
            ]
        ] = []
        for seed_order, seed in enumerate(self._memory_relation_seeds(coarse)):
            if not seed.heading_path or seed.note_id is None:
                continue
            record = self.store.get(seed.note_id)
            if record is None or not is_default_visible(record, now=now):
                continue
            if not _memory_record_matches_request(record, request):
                continue
            for unit in self.index.units(seed.note_id):
                if not _memory_unit_matches_request(unit, request):
                    continue
                relation = _heading_relation(
                    seed.heading_path,
                    unit.heading_path,
                    depth=self.policy.hierarchy_depth,
                )
                if relation is None:
                    continue
                relation_kind, priority, score, distance = relation
                ranked.append(
                    (
                        seed_order,
                        priority,
                        abs(unit.line_start - (seed.line_start or 0)),
                        seed,
                        unit,
                        record,
                        relation_kind,
                        score,
                        distance,
                    )
                )
        ranked.sort(
            key=lambda item: (
                item[0],
                item[1],
                item[2],
                item[4].line_start,
                item[4].unit_id,
            )
        )

        seen: set[tuple[str, str]] = set()
        hits: list[SearchHit] = []
        for (
            _,
            _,
            _,
            seed,
            unit,
            record,
            relation_kind,
            score,
            distance,
        ) in ranked:
            key = ("memory", f"{unit.note_id}:{unit.line_start}-{unit.line_end}")
            if key in seen:
                continue
            seen.add(key)
            hits.append(
                self._memory_unit_hit(
                    unit,
                    record,
                    request,
                    route="memory_hierarchy",
                    rank=len(hits) + 1,
                    score=score,
                    related_to=seed.source_id,
                    relation_kind=relation_kind,
                    relation_distance=distance,
                    relation_filters=_memory_relation_filters(request),
                )
            )
            if len(hits) >= limit:
                break
        return tuple(hits), (
            RouteDiagnostic(
                route="memory_hierarchy",
                status="ok" if hits else "empty",
                candidate_count=len(hits),
                latency_ms=(time.perf_counter() - started) * 1000,
            ),
        )

    def _memory_graph_hits(
        self,
        coarse: tuple[SearchHit, ...],
        request: SearchRequest,
        *,
        now: datetime,
    ) -> tuple[tuple[SearchHit, ...], tuple[RouteDiagnostic, ...]]:
        if (
            not self.policy.graph_enabled
            or not self.policy.route_enabled("memory_graph")
        ):
            return (), ()
        started = time.perf_counter()
        limit = self.policy.budget_for(
            "memory_graph",
            self.policy.graph_route_limit,
        )
        seeds = self._memory_relation_seeds(coarse)
        seed_by_note: dict[str, SearchHit] = {}
        for seed in seeds:
            if seed.note_id is not None:
                seed_by_note.setdefault(seed.note_id, seed)
        if not seed_by_note:
            return (), (
                RouteDiagnostic(
                    route="memory_graph",
                    status="empty",
                    candidate_count=0,
                    latency_ms=(time.perf_counter() - started) * 1000,
                ),
            )
        relations = self.index.graph_relations(
            tuple(seed_by_note),
            limit=max(limit * 4, limit),
        )
        seen_relations: set[tuple[str, str, str]] = set()
        seen_units: set[tuple[str, str]] = set()
        hits: list[SearchHit] = []
        for relation in relations:
            relation_key = (
                relation.source_note_id,
                relation.target_note_id,
                relation.kind,
            )
            if relation_key in seen_relations:
                continue
            seen_relations.add(relation_key)
            if relation.target_note_id == relation.source_note_id:
                continue
            record = self.store.get(relation.target_note_id)
            if record is None or not is_default_visible(record, now=now):
                continue
            if not _memory_record_matches_request(record, request):
                continue
            seed = seed_by_note.get(relation.source_note_id)
            if seed is None:
                continue
            for unit in self.index.units(relation.target_note_id):
                if not _memory_unit_matches_request(unit, request):
                    continue
                unit_key = (
                    unit.note_id,
                    f"{unit.line_start}-{unit.line_end}",
                )
                if unit_key in seen_units:
                    continue
                seen_units.add(unit_key)
                hits.append(
                    self._memory_unit_hit(
                        unit,
                        record,
                        request,
                        route="memory_graph",
                        rank=len(hits) + 1,
                        score=_relation_score(relation),
                        related_to=seed.source_id,
                        relation_kind=relation.kind,
                        relation_distance=1,
                        relation_filters=_memory_relation_filters(request),
                    )
                )
                if len(hits) >= limit:
                    break
            if len(hits) >= limit:
                break
        return tuple(hits), (
            RouteDiagnostic(
                route="memory_graph",
                status="ok" if hits else "empty",
                candidate_count=len(hits),
                latency_ms=(time.perf_counter() - started) * 1000,
            ),
        )

    def _memory_relation_seeds(
        self,
        coarse: tuple[SearchHit, ...],
    ) -> tuple[SearchHit, ...]:
        return tuple(
            hit
            for hit in coarse[: self.policy.relation_seed_limit]
            if hit.domain is SearchDomain.MEMORY and hit.note_id is not None
        )

    def _memory_relation_routes_active(self) -> bool:
        return (
            self.policy.hierarchy_enabled
            and self.policy.route_enabled("memory_hierarchy")
        ) or (
            self.policy.graph_enabled
            and self.policy.route_enabled("memory_graph")
        )

    def _relation_seed_groups(
        self,
        groups: tuple[tuple[SearchHit, ...], ...],
    ) -> tuple[tuple[SearchHit, ...], ...]:
        return tuple(
            group[: self.policy.relation_seed_limit]
            for group in groups
        )

    def _evidence_relation_routes_active(self) -> bool:
        return (
            self.policy.hierarchy_enabled
            and self.policy.route_enabled("evidence_hierarchy")
        )

    def _memory_unit_hit(
        self,
        unit: IndexedUnit,
        record: MemoryRecord,
        request: SearchRequest,
        *,
        route: str,
        rank: int,
        score: float,
        related_to: str | None,
        relation_kind: str | None,
        relation_distance: int = 1,
        relation_filters: tuple[str, ...] = (),
    ) -> SearchHit:
        relations = (
            (
                RelationContribution(
                    route=route,
                    related_to=related_to,
                    relation_kind=relation_kind,
                    distance=relation_distance,
                    weight=score,
                    lifecycle_filters=relation_filters,
                ),
            )
            if related_to is not None and relation_kind is not None
            else ()
        )
        return SearchHit(
            domain=SearchDomain.MEMORY,
            source_id=unit.unit_id,
            note_id=unit.note_id,
            path=unit.path,
            line_start=unit.line_start,
            line_end=unit.line_end,
            heading_path=unit.heading_path,
            representation=unit.representation,
            state=record.state,
            updated_at=record.updated_at,
            valid_until=record.valid_until,
            last_verified_at=record.last_verified_at,
            priority_hint=(
                None
                if record.priority_hint is None
                else record.priority_hint.value
            ),
            superseded_by=record.superseded_by,
            excerpt=make_excerpt(
                unit.content,
                request.query,
                request.excerpt_chars,
            ),
            score=score,
            content_hash=unit.content_hash,
            document_type="memory_unit",
            routes=(
                RouteContribution(
                    route=route,
                    rank=rank,
                    score=score,
                ),
            ),
            related_to=related_to,
            relation_kind=relation_kind,
            relations=relations,
        )

    def _search_memory_lexical(
        self,
        request: SearchRequest,
        match_query: str,
        *,
        limit: int,
        now: datetime,
    ) -> tuple[SearchHit, ...]:
        if not match_query:
            return ()
        table = _fts_table(
            request.query,
            "index_units_fts",
            "index_units_fts_cjk",
        )
        where = [
            f"{table} MATCH ?",
            "records.state = 'active'",
            "(records.valid_until IS NULL OR "
            "datetime(records.valid_until) > datetime(?))",
            "("
            "records.verified_content_hash = records.content_hash "
            "OR (records.verified_content_hash IS NULL "
            "AND records.last_verified_at IS NULL)"
            ")",
        ]
        values: list[object] = [match_query, now.isoformat()]
        if request.path_prefix is not None:
            where.append("index_units.path LIKE ? ESCAPE '\\'")
            values.append(_like_prefix(request.path_prefix))
        if request.after is not None:
            where.append("records.updated_at >= ?")
            values.append(request.after.isoformat())
        if request.before is not None:
            where.append("records.updated_at < ?")
            values.append(request.before.isoformat())
        values.append(limit)

        connection = self._connect()
        try:
            rows = connection.execute(
                f"SELECT index_units.*, -bm25({table}) AS score, "
                "records.state AS record_state, records.updated_at AS updated_at, "
                "records.valid_until AS valid_until, "
                "records.last_verified_at AS last_verified_at, "
                "records.priority_hint AS priority_hint, "
                "records.superseded_by AS superseded_by "
                f"FROM {table} "
                f"JOIN index_units ON index_units.unit_id = {table}.unit_id "
                "JOIN records ON records.id = index_units.note_id "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY score DESC, index_units.path, index_units.line_start, "
                "index_units.unit_id LIMIT ?",
                tuple(values),
            ).fetchall()
        finally:
            connection.close()

        return tuple(
            SearchHit(
                domain=SearchDomain.MEMORY,
                source_id=row["unit_id"],
                note_id=row["note_id"],
                path=row["path"],
                line_start=row["line_start"],
                line_end=row["line_end"],
                heading_path=tuple(json.loads(row["heading_path"])),
                representation=row["representation"],
                state=MemoryState(row["record_state"]),
                updated_at=datetime.fromisoformat(row["updated_at"]),
                valid_until=(
                    None
                    if row["valid_until"] is None
                    else datetime.fromisoformat(row["valid_until"])
                ),
                last_verified_at=(
                    None
                    if row["last_verified_at"] is None
                    else datetime.fromisoformat(row["last_verified_at"])
                ),
                priority_hint=row["priority_hint"],
                superseded_by=row["superseded_by"],
                excerpt=make_excerpt(
                    row["content"],
                    request.query,
                    request.excerpt_chars,
                ),
                score=float(row["score"]),
                content_hash=row["content_hash"],
                document_type="memory_unit",
                routes=(
                    RouteContribution(
                        route="memory_fts",
                        rank=rank,
                        score=float(row["score"]),
                    ),
                ),
            )
            for rank, row in enumerate(rows, 1)
        )

    def _search_memory_recent(
        self,
        request: SearchRequest,
        match_query: str,
        *,
        limit: int,
        now: datetime,
    ) -> tuple[SearchHit, ...]:
        table = _fts_table(
            request.query,
            "index_units_fts",
            "index_units_fts_cjk",
        )
        where = [
            f"{table} MATCH ?",
            "records.state = 'active'",
            "(records.valid_until IS NULL OR "
            "datetime(records.valid_until) > datetime(?))",
            "("
            "records.verified_content_hash = records.content_hash "
            "OR (records.verified_content_hash IS NULL "
            "AND records.last_verified_at IS NULL)"
            ")",
            "records.updated_at >= ?",
            "records.updated_at < ?",
        ]
        values: list[object] = [
            match_query,
            now.isoformat(),
            request.after.isoformat(),
            request.before.isoformat(),
        ]
        if request.path_prefix is not None:
            where.append("index_units.path LIKE ? ESCAPE '\\'")
            values.append(_like_prefix(request.path_prefix))
        values.append(limit)

        connection = self._connect()
        try:
            rows = connection.execute(
                f"SELECT index_units.*, -bm25({table}) AS lexical_score, "
                "records.state AS record_state, records.updated_at AS updated_at, "
                "records.valid_until AS valid_until, "
                "records.last_verified_at AS last_verified_at, "
                "records.priority_hint AS priority_hint, "
                "records.superseded_by AS superseded_by "
                f"FROM {table} "
                f"JOIN index_units ON index_units.unit_id = {table}.unit_id "
                "JOIN records ON records.id = index_units.note_id "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY records.updated_at DESC, lexical_score DESC, "
                "index_units.path, index_units.line_start, index_units.unit_id "
                "LIMIT ?",
                tuple(values),
            ).fetchall()
        finally:
            connection.close()

        return tuple(
            SearchHit(
                domain=SearchDomain.MEMORY,
                source_id=row["unit_id"],
                note_id=row["note_id"],
                path=row["path"],
                line_start=row["line_start"],
                line_end=row["line_end"],
                heading_path=tuple(json.loads(row["heading_path"])),
                representation=row["representation"],
                state=MemoryState(row["record_state"]),
                updated_at=datetime.fromisoformat(row["updated_at"]),
                valid_until=(
                    None
                    if row["valid_until"] is None
                    else datetime.fromisoformat(row["valid_until"])
                ),
                last_verified_at=(
                    None
                    if row["last_verified_at"] is None
                    else datetime.fromisoformat(row["last_verified_at"])
                ),
                priority_hint=row["priority_hint"],
                superseded_by=row["superseded_by"],
                excerpt=make_excerpt(
                    row["content"],
                    request.query,
                    request.excerpt_chars,
                ),
                score=datetime.fromisoformat(row["updated_at"]).timestamp(),
                content_hash=row["content_hash"],
                document_type="memory_unit",
                routes=(
                    RouteContribution(
                        route="memory_recent",
                        rank=rank,
                        score=datetime.fromisoformat(
                            row["updated_at"]
                        ).timestamp(),
                    ),
                ),
            )
            for rank, row in enumerate(rows, 1)
        )

    def _search_evidence(
        self,
        request: SearchRequest,
        match_query: str,
        now: datetime,
    ) -> tuple[
        tuple[SearchHit, ...],
        int | None,
        tuple[RouteDiagnostic, ...],
        int | None,
    ]:
        candidate_limit = self.policy.candidate_limit(
            request.limit,
            request.cursor,
        )
        if self._evidence_relation_routes_active():
            candidate_limit = max(
                candidate_limit,
                self.policy.relation_seed_limit,
            )
        event_limit = self.policy.budget_for(
            "evidence_event_fts",
            candidate_limit,
        )
        element_limit = self.policy.budget_for(
            "evidence_element_fts",
            candidate_limit,
        )
        if match_query and self.policy.route_enabled("evidence_event_fts"):
            events = self._search_evidence_events(
                request,
                match_query,
                limit=event_limit,
            )
        else:
            events = ()
        semantic_limit = self.policy.budget_for(
            "semantic_evidence",
            candidate_limit,
        )
        semantic, diagnostics = (
            self._guard_optional_route(
                "semantic_evidence",
                lambda: self._semantic_hits(
                    request,
                    domain="evidence",
                    limit=semantic_limit,
                    now=now,
                ),
            )
            if self.policy.route_enabled("semantic_evidence")
            else ((), ())
        )
        recent, temporal_diagnostics = self._guard_optional_route(
            "evidence_recent",
            lambda: self._temporal_hits(
                request,
                route="evidence_recent",
                match_query=match_query,
                now=now,
            ),
        )
        coarse = _select_hits(
            self._fuse_ranked_hits(
                self._relation_seed_groups((events, semantic, recent))
            ),
            request,
        )
        coarse_parent_ids = tuple(
            dict.fromkeys(
                hit.parent_source_id or hit.source_id
                for hit in coarse
                if hit.document_type == "event"
                and (hit.parent_source_id or hit.source_id)
            )
        )
        lexical_parent_ids = coarse_parent_ids[
            : self.policy.element_followup_limit
        ]
        semantic_parent_ids = coarse_parent_ids[
            : self.policy.semantic_element_parent_limit
        ]
        elements: tuple[SearchHit, ...] = ()
        if (
            match_query
            and not coarse_parent_ids
            and self.policy.element_global_fallback
            and self.policy.route_enabled("evidence_element_fts")
        ):
            elements = self._search_evidence_elements(
                request,
                match_query,
                limit=element_limit,
            )
        followup_elements: tuple[SearchHit, ...] = ()
        semantic_elements: tuple[SearchHit, ...] = ()
        if (
            match_query
            and lexical_parent_ids
            and self.policy.route_enabled("evidence_element_fts")
        ):
            followup_elements = self._search_evidence_elements(
                replace(
                    request,
                    parent_source_ids=lexical_parent_ids,
                ),
                match_query,
                limit=self.policy.element_followup_limit,
            )
        element_diagnostics: tuple[RouteDiagnostic, ...] = ()
        if (
            semantic_parent_ids
            and self.policy.semantic_element_limit > 0
            and self.policy.route_enabled("semantic_element")
        ):
            semantic_elements, element_diagnostics = self._guard_optional_route(
                "semantic_element",
                lambda: self._semantic_element_hits(
                    request,
                    parent_ids=semantic_parent_ids,
                    limit=self.policy.semantic_element_limit,
                ),
            )
        hierarchy, hierarchy_diagnostics = self._guard_optional_route(
            "evidence_hierarchy",
            lambda: self._evidence_hierarchy_hits(
                (
                    coarse
                    + elements[: self.policy.relation_seed_limit]
                    + semantic_elements[: self.policy.relation_seed_limit]
                ),
                request,
            ),
        )
        fused = self._fuse_ranked_hits(
            (
                events,
                elements,
                semantic,
                followup_elements,
                semantic_elements,
                recent,
                hierarchy,
            )
        )
        fused, rerank_diagnostics = self._rerank_if_enabled(fused, request)
        fused = _select_hits(fused, request)
        fused = self._append_neighbors(fused, request, now=now)
        if self.policy.group_by_session:
            fused = _group_by_session(fused)
        diagnostics = (
            RouteDiagnostic(
                route="evidence_event_fts",
                status="ok" if events else "empty",
                candidate_count=len(events),
            ),
            RouteDiagnostic(
                route="evidence_element_fts",
                status="ok" if elements else "empty",
                candidate_count=len(elements),
            ),
            RouteDiagnostic(
                route="evidence_element_followup",
                status="ok" if followup_elements else "empty",
                candidate_count=len(followup_elements),
            ),
            *diagnostics,
            *element_diagnostics,
            *temporal_diagnostics,
            *hierarchy_diagnostics,
            *rerank_diagnostics,
        )
        (
            hits,
            next_cursor,
            diagnostics,
            snapshot_bytes,
        ) = self._page_with_snapshot(
            fused,
            request,
            diagnostics,
        )
        return hits, next_cursor, diagnostics, snapshot_bytes

    def _temporal_hits(
        self,
        request: SearchRequest,
        *,
        route: str,
        match_query: str,
        now: datetime,
    ) -> tuple[tuple[SearchHit, ...], tuple[RouteDiagnostic, ...]]:
        if (
            not self.policy.temporal_enabled
            or not self.policy.route_enabled(route)
        ):
            return (), ()
        started = time.perf_counter()
        if request.after is None or request.before is None:
            return (), (
                RouteDiagnostic(
                    route=route,
                    status="empty",
                    message="temporal routing requires after and before",
                    latency_ms=(time.perf_counter() - started) * 1000,
                ),
            )
        if self.policy.temporal_window(request.after, request.before) is None:
            return (), (
                RouteDiagnostic(
                    route=route,
                    status="unavailable",
                    message=(
                        "temporal window exceeds "
                        f"{self.policy.temporal_max_window_days} days"
                    ),
                    latency_ms=(time.perf_counter() - started) * 1000,
                ),
            )
        if not match_query:
            return (), (
                RouteDiagnostic(
                    route=route,
                    status="empty",
                    candidate_count=0,
                    latency_ms=(time.perf_counter() - started) * 1000,
                ),
            )
        limit = self.policy.budget_for(
            route,
            self.policy.temporal_route_limit,
        )
        if route == "memory_recent":
            hits = self._search_memory_recent(
                request,
                match_query,
                limit=limit,
                now=now,
            )
        else:
            hits = self._search_evidence_recent(
                request,
                match_query,
                limit=limit,
                now=now,
            )
        return hits, (
            RouteDiagnostic(
                route=route,
                status="ok" if hits else "empty",
                candidate_count=len(hits),
                latency_ms=(time.perf_counter() - started) * 1000,
            ),
        )

    def _evidence_hierarchy_hits(
        self,
        seeds: tuple[SearchHit, ...],
        request: SearchRequest,
    ) -> tuple[tuple[SearchHit, ...], tuple[RouteDiagnostic, ...]]:
        if (
            not self.policy.hierarchy_enabled
            or not self.policy.route_enabled("evidence_hierarchy")
        ):
            return (), ()
        started = time.perf_counter()
        limit = self.policy.budget_for(
            "evidence_hierarchy",
            self.policy.hierarchy_route_limit,
        )
        selected_seeds = tuple(
            seed
            for seed in seeds[: self.policy.relation_seed_limit]
            if seed.domain is SearchDomain.EVIDENCE
            and seed.parent_source_id is not None
        )
        hits: list[SearchHit] = []
        seen_events: set[str] = set()
        seen_elements: set[str] = set()

        def append_event(
            seed: SearchHit,
            document: EvidenceDocument,
            *,
            relation_kind: str,
            score: float,
        ) -> None:
            if document.source_id in seen_events or len(hits) >= limit:
                return
            seen_events.add(document.source_id)
            hits.append(
                self._evidence_event_hit(
                    document,
                    request,
                    route="evidence_hierarchy",
                    rank=len(hits) + 1,
                    score=score,
                    related_to=seed.source_id,
                    relation_kind=relation_kind,
                )
            )

        def append_element(
            seed: SearchHit,
            element: AccessibilityElement,
            document: EvidenceDocument,
            *,
            relation_kind: str,
            score: float,
        ) -> None:
            if element.element_id in seen_elements or len(hits) >= limit:
                return
            seen_elements.add(element.element_id)
            hits.append(
                self._evidence_element_hit(
                    element,
                    document,
                    request,
                    route="evidence_hierarchy",
                    rank=len(hits) + 1,
                    score=score,
                    related_to=seed.source_id,
                    relation_kind=relation_kind,
                )
            )

        for seed in selected_seeds:
            parent_source_id = seed.parent_source_id
            if parent_source_id is None:
                continue
            document = self.evidence_index.document(parent_source_id)
            if document is None:
                continue
            if seed.document_type == "event":
                for element in self.evidence_index.elements_for_parent(
                    parent_source_id
                ):
                    append_element(
                        seed,
                        element,
                        document,
                        relation_kind="element_child",
                        score=0.8,
                    )
                continue
            append_event(
                seed,
                document,
                relation_kind="event_parent",
                score=0.9,
            )
            for element in self.evidence_index.elements_for_parent(
                parent_source_id
            ):
                if element.element_id == seed.element_id:
                    continue
                append_element(
                    seed,
                    element,
                    document,
                    relation_kind="element_sibling",
                    score=0.7,
                )
        return tuple(hits), (
            RouteDiagnostic(
                route="evidence_hierarchy",
                status="ok" if hits else "empty",
                candidate_count=len(hits),
                latency_ms=(time.perf_counter() - started) * 1000,
            ),
        )

    def _evidence_event_hit(
        self,
        document: EvidenceDocument,
        request: SearchRequest,
        *,
        route: str,
        rank: int,
        score: float,
        related_to: str | None,
        relation_kind: str | None,
    ) -> SearchHit:
        relations = (
            (
                RelationContribution(
                    route=route,
                    related_to=related_to,
                    relation_kind=relation_kind,
                    distance=1,
                    weight=score,
                    lifecycle_filters=_evidence_relation_filters(request),
                ),
            )
            if related_to is not None and relation_kind is not None
            else ()
        )
        return SearchHit(
            domain=SearchDomain.EVIDENCE,
            source_id=document.source_id,
            session_id=document.session_id,
            event_index=document.event_index,
            line_start=document.line_number,
            line_end=document.line_number,
            kind=document.kind,
            excerpt=make_excerpt(
                document.content,
                request.query,
                request.excerpt_chars,
            ),
            score=score,
            content_hash=document.content_hash,
            document_type="event",
            parent_source_id=document.source_id,
            routes=(
                RouteContribution(
                    route=route,
                    rank=rank,
                    score=score,
                ),
            ),
            related_to=related_to,
            relation_kind=relation_kind,
            relations=relations,
        )

    def _evidence_element_hit(
        self,
        element: AccessibilityElement,
        document: EvidenceDocument,
        request: SearchRequest,
        *,
        route: str,
        rank: int,
        score: float,
        related_to: str | None,
        relation_kind: str | None,
    ) -> SearchHit:
        relations = (
            (
                RelationContribution(
                    route=route,
                    related_to=related_to,
                    relation_kind=relation_kind,
                    distance=1,
                    weight=score,
                    lifecycle_filters=_evidence_relation_filters(request),
                ),
            )
            if related_to is not None and relation_kind is not None
            else ()
        )
        return SearchHit(
            domain=SearchDomain.EVIDENCE,
            source_id=element.element_id,
            session_id=element.session_id,
            event_index=element.event_index,
            line_start=element.evidence_line_number,
            line_end=element.evidence_line_number,
            kind=document.kind,
            excerpt=make_excerpt(
                element.context or element.content,
                request.query,
                request.excerpt_chars,
            ),
            score=score,
            content_hash=document.content_hash,
            document_type="element",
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
            routes=(
                RouteContribution(
                    route=route,
                    rank=rank,
                    score=score,
                ),
            ),
            related_to=related_to,
            relation_kind=relation_kind,
            relations=relations,
        )

    def _rerank_if_enabled(
        self,
        hits: tuple[SearchHit, ...],
        request: SearchRequest,
    ) -> tuple[tuple[SearchHit, ...], tuple[RouteDiagnostic, ...]]:
        if not self.policy.rerank_enabled:
            return hits, ()
        if not hits:
            return hits, (
                RouteDiagnostic(
                    route="rerank",
                    status="empty",
                    message="no fused candidates",
                ),
            )
        if self.reranker is None:
            return hits, (
                RouteDiagnostic(
                    route="rerank",
                    status="unavailable",
                    message="semantic index is not configured",
                ),
            )

        top_n = min(
            len(hits),
            self.policy.rerank_top_n,
            self.policy.maximum_candidates,
        )
        prefix = hits[:top_n]
        candidates = tuple(
            self._rerank_candidate(hit)
            for hit in prefix
        )
        started = time.perf_counter()
        try:
            outcome = self.reranker.rerank(
                request.query,
                candidates,
                deadline=time.monotonic() + self.policy.rerank_timeout_seconds,
                max_backfill=top_n,
            )
            if len(outcome.scores) != top_n:
                raise ValueError(
                    "reranker returned the wrong score count: "
                    f"{len(outcome.scores)} != {top_n}"
                )
            reranked, scored_count = apply_rerank_scores(
                prefix,
                outcome.scores,
                weight=self.policy.rerank_weight,
                score_floor=(
                    max(hit.score for hit in hits[top_n:]) + 1.0
                    if top_n < len(hits)
                    else 0.0
                ),
            )
        except RetrievalIntegrityError:
            raise
        except SemanticBusy as exc:
            return hits, (
                RouteDiagnostic(
                    route="rerank",
                    status="busy",
                    message=str(exc),
                    retryable=True,
                    error_class=type(exc).__name__,
                    candidate_count=top_n,
                    latency_ms=(time.perf_counter() - started) * 1000,
                ),
            )
        except sqlite3.DatabaseError as exc:
            if _is_integrity_database_error(exc):
                raise RetrievalIntegrityError(str(exc)) from exc
            if not self.policy.rerank_fail_open:
                raise
            return hits, (
                RouteDiagnostic(
                    route="rerank",
                    status="unavailable",
                    message=f"{type(exc).__name__}: {exc}",
                    error_class=type(exc).__name__,
                    candidate_count=top_n,
                    latency_ms=(time.perf_counter() - started) * 1000,
                ),
            )
        except (EmbeddingUnavailable, ValueError) as exc:
            if not self.policy.rerank_fail_open:
                raise
            return hits, (
                RouteDiagnostic(
                    route="rerank",
                    status=(
                        "timeout"
                        if (
                            "deadline" in str(exc).lower()
                            or "timeout" in str(exc).lower()
                        )
                        else "unavailable"
                    ),
                    message=str(exc),
                    error_class=type(exc).__name__,
                    candidate_count=top_n,
                    latency_ms=(time.perf_counter() - started) * 1000,
                ),
            )

        latency_ms = (time.perf_counter() - started) * 1000
        return reranked + hits[top_n:], (
            RouteDiagnostic(
                route="rerank",
                status="ok" if scored_count else "empty",
                message=f"scored {scored_count}/{top_n} candidates",
                candidate_count=top_n,
                latency_ms=latency_ms,
                query_embedding_ms=outcome.query_embedding_ms,
                scored_count=scored_count,
            ),
        )

    def _guard_optional_route(
        self,
        route: str,
        operation: Callable[
            [],
            tuple[tuple[SearchHit, ...], tuple[RouteDiagnostic, ...]],
        ],
    ) -> tuple[tuple[SearchHit, ...], tuple[RouteDiagnostic, ...]]:
        started = time.perf_counter()
        try:
            return operation()
        except RetrievalIntegrityError:
            raise
        except SemanticBusy as exc:
            return (), (
                RouteDiagnostic(
                    route=route,
                    status="busy",
                    message=str(exc),
                    retryable=True,
                    error_class=type(exc).__name__,
                    latency_ms=(time.perf_counter() - started) * 1000,
                ),
            )
        except sqlite3.DatabaseError as exc:
            if _is_integrity_database_error(exc):
                raise RetrievalIntegrityError(str(exc)) from exc
            message = f"{type(exc).__name__}: {exc}"
            return (), (
                RouteDiagnostic(
                    route=route,
                    status="unavailable",
                    message=message,
                    error_class=type(exc).__name__,
                    latency_ms=(time.perf_counter() - started) * 1000,
                ),
            )
        except EmbeddingUnavailable as exc:
            message = f"{type(exc).__name__}: {exc}"
            return (), (
                RouteDiagnostic(
                    route=route,
                    status=(
                        "timeout"
                        if (
                            "deadline" in message.lower()
                            or "timeout" in message.lower()
                        )
                        else "unavailable"
                    ),
                    message=message,
                    error_class=type(exc).__name__,
                    latency_ms=(time.perf_counter() - started) * 1000,
                ),
            )

    def _page_with_snapshot(
        self,
        rows: tuple[SearchHit, ...],
        request: SearchRequest,
        diagnostics: tuple[RouteDiagnostic, ...],
    ) -> tuple[
        tuple[SearchHit, ...],
        int | None,
        tuple[RouteDiagnostic, ...],
        int | None,
    ]:
        hits, next_cursor = _page(rows, request)
        if next_cursor is None:
            return hits, None, diagnostics, None
        estimated_bytes = _snapshot_bytes(rows, diagnostics)
        if estimated_bytes > self.cursor_snapshot_bytes_limit:
            return (
                hits,
                None,
                (
                    *diagnostics,
                    RouteDiagnostic(
                        route="cursor",
                        status="unavailable",
                        message="pagination snapshot exceeds byte budget",
                        error_class="SnapshotBudgetExceeded",
                    ),
                ),
                estimated_bytes,
            )
        now = time.monotonic()
        with self._cursor_lock:
            expired = [
                token
                for token, snapshot in self._cursor_snapshots.items()
                if snapshot.expires_at <= now
            ]
            for token in expired:
                snapshot = self._cursor_snapshots.pop(token)
                self._cursor_snapshot_bytes -= snapshot.estimated_bytes
            while len(self._cursor_snapshots) >= self.cursor_snapshot_limit:
                oldest = min(
                    self._cursor_snapshots,
                    key=lambda token: self._cursor_snapshots[token].expires_at,
                )
                snapshot = self._cursor_snapshots.pop(oldest)
                self._cursor_snapshot_bytes -= snapshot.estimated_bytes
            while (
                self._cursor_snapshot_bytes + estimated_bytes
                > self.cursor_snapshot_bytes_limit
                and self._cursor_snapshots
            ):
                oldest = min(
                    self._cursor_snapshots,
                    key=lambda token: self._cursor_snapshots[token].expires_at,
                )
                snapshot = self._cursor_snapshots.pop(oldest)
                self._cursor_snapshot_bytes -= snapshot.estimated_bytes
            self._cursor_tokens += 1
            token = self._cursor_tokens
            self._cursor_snapshots[token] = _SearchSnapshot(
                token=token,
                signature=_request_signature(request),
                rows=rows,
                diagnostics=diagnostics,
                expires_at=now + self.cursor_snapshot_ttl_seconds,
                estimated_bytes=estimated_bytes,
            )
            self._cursor_snapshot_bytes += estimated_bytes
        return (
            hits,
            _encode_snapshot_cursor(token, next_cursor),
            diagnostics,
            estimated_bytes,
        )

    def _rerank_candidate(self, hit: SearchHit) -> RerankCandidate:
        text = ""
        representation = "document"
        if hit.domain is SearchDomain.MEMORY:
            unit = self.index.unit(hit.source_id)
            if unit is not None:
                text = unit.content
        elif hit.document_type == "element" and hit.element_id is not None:
            representation = "element"
            element = self.evidence_index.element(hit.element_id)
            if element is not None:
                text = element.context or element.content
        else:
            document = self.evidence_index.document(hit.source_id)
            if document is not None:
                if (
                    hit.content_start is not None
                    and hit.content_end is not None
                ):
                    text = document.content[
                        hit.content_start : hit.content_end
                    ]
                else:
                    text = document.content
        if self.semantic_index is not None:
            text = text[: self.semantic_index.max_chars_per_document]
        return RerankCandidate(
            hit=hit,
            text=text,
            representation=representation,
        )

    def _search_evidence_events(
        self,
        request: SearchRequest,
        match_query: str,
        *,
        limit: int,
    ) -> tuple[SearchHit, ...]:
        evidence_table = _fts_table(request.query, "evidence_fts", "evidence_fts_cjk")
        where = [f"{evidence_table} MATCH ?"]
        values: list[object] = [match_query]
        if request.session_ids:
            placeholders = ",".join("?" for _ in request.session_ids)
            where.append(f"evidence_documents.session_id IN ({placeholders})")
            values.extend(request.session_ids)
        if request.after is not None:
            where.append("evidence_documents.created_at >= ?")
            values.append(request.after.isoformat())
        if request.before is not None:
            where.append("evidence_documents.created_at < ?")
            values.append(request.before.isoformat())
        values.append(limit)

        connection = self._connect()
        try:
            rows = connection.execute(
                f"SELECT evidence_documents.*, -bm25({evidence_table}) AS score "
                f"FROM {evidence_table} "
                "JOIN evidence_documents "
                f"ON evidence_documents.source_id = {evidence_table}.source_id "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY score DESC, evidence_documents.session_id, "
                "evidence_documents.event_index LIMIT ?",
                tuple(values),
            ).fetchall()
        finally:
            connection.close()

        hits = tuple(
            SearchHit(
                domain=SearchDomain.EVIDENCE,
                source_id=row["source_id"],
                session_id=row["session_id"],
                event_index=row["event_index"],
                line_start=row["line_number"],
                line_end=row["line_number"],
                kind=row["kind"],
                excerpt=make_excerpt(
                    row["content"],
                    request.query,
                    request.excerpt_chars,
                ),
                score=float(row["score"]),
                content_hash=row["content_hash"],
                document_type="event",
                parent_source_id=row["source_id"],
                routes=(
                    RouteContribution(
                        route="evidence_event_fts",
                        rank=rank,
                        score=float(row["score"]),
                    ),
                ),
            )
            for rank, row in enumerate(rows, 1)
        )
        return hits

    def _search_evidence_recent(
        self,
        request: SearchRequest,
        match_query: str,
        *,
        limit: int,
        now: datetime,
    ) -> tuple[SearchHit, ...]:
        del now
        evidence_table = _fts_table(
            request.query,
            "evidence_fts",
            "evidence_fts_cjk",
        )
        where = [
            f"{evidence_table} MATCH ?",
            "evidence_documents.created_at >= ?",
            "evidence_documents.created_at < ?",
        ]
        values: list[object] = [
            match_query,
            request.after.isoformat(),
            request.before.isoformat(),
        ]
        if request.session_ids:
            placeholders = ",".join("?" for _ in request.session_ids)
            where.append(f"evidence_documents.session_id IN ({placeholders})")
            values.extend(request.session_ids)
        values.append(limit)

        connection = self._connect()
        try:
            rows = connection.execute(
                f"SELECT evidence_documents.*, -bm25({evidence_table}) "
                "AS lexical_score "
                f"FROM {evidence_table} "
                "JOIN evidence_documents "
                f"ON evidence_documents.source_id = {evidence_table}.source_id "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY evidence_documents.created_at DESC, lexical_score DESC, "
                "evidence_documents.session_id, evidence_documents.event_index "
                "LIMIT ?",
                tuple(values),
            ).fetchall()
        finally:
            connection.close()

        return tuple(
            SearchHit(
                domain=SearchDomain.EVIDENCE,
                source_id=row["source_id"],
                session_id=row["session_id"],
                event_index=row["event_index"],
                line_start=row["line_number"],
                line_end=row["line_number"],
                kind=row["kind"],
                excerpt=make_excerpt(
                    row["content"],
                    request.query,
                    request.excerpt_chars,
                ),
                score=datetime.fromisoformat(row["created_at"]).timestamp(),
                content_hash=row["content_hash"],
                document_type="event",
                parent_source_id=row["source_id"],
                routes=(
                    RouteContribution(
                        route="evidence_recent",
                        rank=rank,
                        score=datetime.fromisoformat(
                            row["created_at"]
                        ).timestamp(),
                    ),
                ),
            )
            for rank, row in enumerate(rows, 1)
        )

    def _search_evidence_elements(
        self,
        request: SearchRequest,
        match_query: str,
        *,
        limit: int,
    ) -> tuple[SearchHit, ...]:
        element_table = _fts_table(
            request.query,
            "evidence_elements_fts",
            "evidence_elements_fts_cjk",
        )
        where = [f"{element_table} MATCH ?"]
        values: list[object] = [match_query]
        if request.session_ids:
            placeholders = ",".join("?" for _ in request.session_ids)
            where.append(f"evidence_elements.session_id IN ({placeholders})")
            values.extend(request.session_ids)
        if request.parent_source_ids:
            placeholders = ",".join("?" for _ in request.parent_source_ids)
            where.append(
                f"evidence_elements.parent_source_id IN ({placeholders})"
            )
            values.extend(request.parent_source_ids)
        if request.after is not None:
            where.append("evidence_documents.created_at >= ?")
            values.append(request.after.isoformat())
        if request.before is not None:
            where.append("evidence_documents.created_at < ?")
            values.append(request.before.isoformat())
        values.append(limit)

        weights = (
            "0.0, 0.0, 0.0, 0.0, "
            "4.0, 2.0, 1.0, 10.0, 6.0, 1.0, 2.0"
        )
        connection = self._connect()
        try:
            rows = connection.execute(
                f"SELECT evidence_elements.*, evidence_documents.content_hash, "
                f"evidence_documents.kind, -bm25({element_table}, {weights}) AS score "
                f"FROM {element_table} "
                "JOIN evidence_elements "
                f"ON evidence_elements.element_id = {element_table}.element_id "
                "JOIN evidence_documents "
                "ON evidence_documents.source_id = evidence_elements.parent_source_id "
                f"WHERE {' AND '.join(where)} "
                "ORDER BY score DESC, evidence_elements.session_id, "
                "evidence_elements.event_index, evidence_elements.element_order, "
                "evidence_elements.element_id LIMIT ?",
                tuple(values),
            ).fetchall()
        finally:
            connection.close()

        selected_rows: list[tuple[int, sqlite3.Row]] = []
        seen_events: set[tuple[str, int]] = set()
        for rank, row in enumerate(rows, 1):
            event_key = (row["session_id"], row["event_index"])
            if event_key in seen_events:
                continue
            seen_events.add(event_key)
            selected_rows.append((rank, row))

        return tuple(
            SearchHit(
                domain=SearchDomain.EVIDENCE,
                source_id=row["element_id"],
                session_id=row["session_id"],
                event_index=row["event_index"],
                line_start=row["evidence_line_number"],
                line_end=row["evidence_line_number"],
                kind=row["kind"],
                excerpt=make_excerpt(
                    row["context"] or row["content"],
                    request.query,
                    request.excerpt_chars,
                ),
                score=float(row["score"]),
                content_hash=row["content_hash"],
                document_type="element",
                parent_source_id=row["parent_source_id"],
                element_id=row["element_id"],
                page_title=row["page_title"],
                region=row["region"],
                role=row["role"],
                name=row["name"],
                value=row["value"],
                element_order=row["element_order"],
                state_index=row["state_index"],
                required=bool(row["required"]),
                readonly=bool(row["readonly"]),
                disabled=bool(row["disabled"]),
                routes=(
                    RouteContribution(
                        route="evidence_element_fts",
                        rank=rank,
                        score=float(row["score"]),
                    ),
                ),
            )
            for rank, row in selected_rows
        )

    def _semantic_hits(
        self,
        request: SearchRequest,
        *,
        domain: str,
        limit: int,
        now: datetime,
    ) -> tuple[tuple[SearchHit, ...], tuple[RouteDiagnostic, ...]]:
        if self.semantic_index is None:
            return (), ()
        route = f"semantic_{domain}"
        started = time.perf_counter()
        try:
            candidates, semantic_stats = self.semantic_index.search_with_stats(
                request.query,
                domain=domain,
                limit=limit,
                deadline=time.monotonic()
                + self.policy.semantic_query_timeout_seconds,
                backfill_seconds=self.policy.semantic_backfill_seconds,
                backfill_max_documents=self.policy.semantic_backfill_max_documents,
                path_prefix=request.path_prefix,
                session_ids=request.session_ids,
                after=request.after,
                before=request.before,
                now=now,
            )
        except EmbeddingUnavailable as exc:
            status = "timeout" if "deadline" in str(exc).lower() else "unavailable"
            return (), (
                RouteDiagnostic(
                    route=route,
                    status=status,
                    message=str(exc),
                    latency_ms=(time.perf_counter() - started) * 1000,
                    pending_count=(
                        self.semantic_index.pending_count(current_identity=True)
                        if self.semantic_index is not None
                        else 0
                    ),
                ),
            )
        latency_ms = (time.perf_counter() - started) * 1000
        pending_count = (
            self.semantic_index.pending_count(current_identity=True)
            if self.semantic_index is not None
            else 0
        )
        top_gap = None
        if len(candidates) >= 2:
            top_gap = candidates[0].score - candidates[1].score
        elif len(candidates) == 1:
            top_gap = candidates[0].score
        hits = tuple(
            SearchHit(
                domain=(
                    SearchDomain.MEMORY
                    if candidate.document.domain == "memory"
                    else SearchDomain.EVIDENCE
                ),
                source_id=candidate.document.source_id,
                note_id=candidate.document.note_id,
                path=candidate.document.path,
                line_start=candidate.document.line_start,
                line_end=candidate.document.line_end,
                content_start=candidate.document.content_start,
                content_end=candidate.document.content_end,
                heading_path=candidate.document.heading_path,
                session_id=candidate.document.session_id,
                event_index=candidate.document.event_index,
                kind=candidate.document.kind,
                representation=candidate.document.representation,
                state=candidate.document.state,
                updated_at=candidate.document.updated_at,
                valid_until=candidate.document.valid_until,
                last_verified_at=candidate.document.last_verified_at,
                priority_hint=candidate.document.priority_hint,
                superseded_by=candidate.document.superseded_by,
                excerpt=make_excerpt(
                    candidate.document.text,
                    request.query,
                    request.excerpt_chars,
                ),
                score=candidate.score,
                content_hash=candidate.document.content_hash,
                document_type=(
                    "memory_unit"
                    if candidate.document.domain == "memory"
                    else "event"
                ),
                parent_source_id=candidate.document.parent_source_id,
                routes=(
                    RouteContribution(
                        route=route,
                        rank=rank,
                        score=candidate.score,
                    ),
                ),
            )
            for rank, candidate in enumerate(candidates, 1)
        )
        if not hits:
            return (), (
                RouteDiagnostic(
                    route=route,
                    status="empty",
                    candidate_count=0,
                    latency_ms=latency_ms,
                    query_embedding_ms=semantic_stats.query_embedding_ms,
                    backfill_missing=semantic_stats.backfill_missing,
                    backfill_attempted=semantic_stats.backfill_attempted,
                    backfill_succeeded=semantic_stats.backfill_succeeded,
                    backfill_deferred=semantic_stats.backfill_deferred,
                    top_gap=top_gap,
                    pending_count=pending_count,
                ),
            )
        return hits, (
            RouteDiagnostic(
                route=route,
                status="ok",
                candidate_count=len(hits),
                latency_ms=latency_ms,
                query_embedding_ms=semantic_stats.query_embedding_ms,
                backfill_missing=semantic_stats.backfill_missing,
                backfill_attempted=semantic_stats.backfill_attempted,
                backfill_succeeded=semantic_stats.backfill_succeeded,
                backfill_deferred=semantic_stats.backfill_deferred,
                top_gap=top_gap,
                pending_count=pending_count,
            ),
        )

    def _fuse_ranked_hits(
        self,
        groups: tuple[tuple[SearchHit, ...], ...],
    ) -> tuple[SearchHit, ...]:
        scores: dict[tuple[str, str], float] = {}
        hits: dict[tuple[str, str], SearchHit] = {}
        routes: dict[tuple[str, str], dict[str, RouteContribution]] = {}
        relations: dict[
            tuple[str, str],
            dict[tuple[str, str, str, int], RelationContribution],
        ] = {}
        first_seen: dict[tuple[str, str], int] = {}
        next_order = 0
        for group in groups:
            for rank, hit in enumerate(group, 1):
                key = _source_key(hit)
                if key not in first_seen:
                    first_seen[key] = next_order
                    next_order += 1
                scores[key] = scores.get(key, 0.0) + 1.0 / (
                    self.policy.rrf_k + rank
                )
                route_map = routes.setdefault(key, {})
                contributions = hit.routes or (
                    RouteContribution(
                        route=f"route-{len(routes)}",
                        rank=rank,
                        score=hit.score,
                    ),
                )
                for contribution in contributions:
                    current = route_map.get(contribution.route)
                    if current is None or contribution.rank < current.rank:
                        route_map[contribution.route] = contribution
                relation_map = relations.setdefault(key, {})
                hit_relations = hit.relations
                if (
                    not hit_relations
                    and hit.related_to is not None
                    and hit.relation_kind is not None
                ):
                    hit_relations = tuple(
                        RelationContribution(
                            route=contribution.route,
                            related_to=hit.related_to,
                            relation_kind=hit.relation_kind,
                            weight=contribution.score,
                        )
                        for contribution in contributions
                    )
                for relation in hit_relations:
                    relation_key = (
                        relation.route,
                        relation.related_to,
                        relation.relation_kind,
                        relation.distance,
                    )
                    relation_map.setdefault(relation_key, relation)
                existing = hits.get(key)
                if existing is None or _prefer_hit(hit, existing):
                    hits[key] = hit
        ranked: list[SearchHit] = []
        for key in scores:
            relation_values = tuple(
                sorted(
                    relations.get(key, {}).values(),
                    key=lambda item: (
                        item.route,
                        item.related_to,
                        item.relation_kind,
                        item.distance,
                    ),
                )
            )
            primary_relation = (
                relation_values[0] if relation_values else None
            )
            selected = hits[key]
            ranked.append(
                replace(
                    selected,
                    score=scores[key],
                    routes=tuple(
                        sorted(
                            routes.get(key, {}).values(),
                            key=lambda item: (item.route, item.rank),
                        )
                    ),
                    related_to=(
                        selected.related_to
                        if selected.related_to is not None
                        else (
                            primary_relation.related_to
                            if primary_relation is not None
                            else None
                        )
                    ),
                    relation_kind=(
                        selected.relation_kind
                        if selected.relation_kind is not None
                        else (
                            primary_relation.relation_kind
                            if primary_relation is not None
                            else None
                        )
                    ),
                    relations=relation_values,
                )
            )
        return tuple(
            sorted(
                ranked,
                key=lambda hit: (
                    -hit.score,
                    first_seen.get(_source_key(hit), 0),
                    hit.session_id or "",
                    hit.event_index if hit.event_index is not None else -1,
                    hit.element_order if hit.element_order is not None else -1,
                    hit.document_type,
                    hit.source_id,
                ),
            )
        )

    def _semantic_element_hits(
        self,
        request: SearchRequest,
        *,
        parent_ids: tuple[str, ...],
        limit: int,
    ) -> tuple[tuple[SearchHit, ...], tuple[RouteDiagnostic, ...]]:
        if self.semantic_index is None:
            return (), ()
        route = "semantic_element"
        started = time.perf_counter()
        try:
            candidates, stats = self.semantic_index.search_elements_with_stats(
                request.query,
                parent_source_ids=parent_ids,
                limit=limit,
                deadline=time.monotonic()
                + self.policy.semantic_query_timeout_seconds,
                backfill_seconds=self.policy.semantic_backfill_seconds,
                backfill_max_documents=self.policy.semantic_backfill_max_documents,
                max_documents=self.policy.semantic_element_document_limit,
            )
        except EmbeddingUnavailable as exc:
            return (), (
                RouteDiagnostic(
                    route=route,
                    status="timeout" if "deadline" in str(exc).lower() else "unavailable",
                    message=str(exc),
                    latency_ms=(time.perf_counter() - started) * 1000,
                    pending_count=self.semantic_index.pending_count(
                        current_identity=True
                    ),
                ),
            )
        latency_ms = (time.perf_counter() - started) * 1000
        top_gap = (
            candidates[0].score - candidates[1].score
            if len(candidates) >= 2
            else (candidates[0].score if candidates else None)
        )
        hits = tuple(
            SearchHit(
                domain=SearchDomain.EVIDENCE,
                source_id=candidate.document.source_id,
                session_id=candidate.document.session_id,
                event_index=candidate.document.event_index,
                line_start=candidate.document.line_start,
                line_end=candidate.document.line_end,
                kind=candidate.document.kind,
                excerpt=make_excerpt(
                    candidate.document.text,
                    request.query,
                    request.excerpt_chars,
                ),
                score=candidate.score,
                content_hash=candidate.document.content_hash,
                document_type="element",
                parent_source_id=candidate.document.parent_source_id,
                element_id=candidate.document.element_id,
                page_title=candidate.document.page_title,
                region=candidate.document.region,
                role=candidate.document.role,
                name=candidate.document.name,
                value=candidate.document.value,
                element_order=candidate.document.element_order,
                state_index=candidate.document.state_index,
                required=candidate.document.required,
                readonly=candidate.document.readonly,
                disabled=candidate.document.disabled,
                routes=(
                    RouteContribution(
                        route=route,
                        rank=rank,
                        score=candidate.score,
                    ),
                ),
            )
            for rank, candidate in enumerate(candidates, 1)
        )
        pending_count = self.semantic_index.pending_count(current_identity=True)
        return hits, (
            RouteDiagnostic(
                route=route,
                status="ok" if hits else "empty",
                candidate_count=len(hits),
                latency_ms=latency_ms,
                query_embedding_ms=stats.query_embedding_ms,
                backfill_missing=stats.backfill_missing,
                backfill_attempted=stats.backfill_attempted,
                backfill_succeeded=stats.backfill_succeeded,
                backfill_deferred=stats.backfill_deferred,
                top_gap=top_gap,
                pending_count=pending_count,
            ),
        )

    def _append_neighbors(
        self,
        hits: tuple[SearchHit, ...],
        request: SearchRequest,
        *,
        now: datetime,
    ) -> tuple[SearchHit, ...]:
        if self.policy.neighbor_limit <= 0:
            return hits
        selected = list(hits[: request.cursor + request.limit])
        existing = {_source_key(hit) for hit in selected}
        extras: list[SearchHit] = []
        for hit in selected:
            for neighbor in self._neighbor_hits(hit, request, now=now):
                key = _source_key(neighbor)
                if key in existing:
                    continue
                existing.add(key)
                extras.append(neighbor)
                if len(extras) >= self.policy.neighbor_limit:
                    break
            if len(extras) >= self.policy.neighbor_limit:
                break
        return tuple(selected + extras)

    def _neighbor_hits(
        self,
        hit: SearchHit,
        request: SearchRequest,
        *,
        now: datetime,
    ) -> tuple[SearchHit, ...]:
        distance = self.policy.neighbor_distance
        if distance < 1:
            return ()
        if hit.domain is SearchDomain.MEMORY:
            if hit.note_id is None:
                return ()
            record = self.store.get(hit.note_id)
            if record is None or not is_default_visible(record, now=now):
                return ()
            units = self.index.units(hit.note_id)
            position = next(
                (
                    index
                    for index, unit in enumerate(units)
                    if unit.unit_id == hit.source_id
                ),
                None,
            )
            if position is None:
                return ()
            neighbors: list[SearchHit] = []
            for offset in range(1, distance + 1):
                for target in (position - offset, position + offset):
                    if not 0 <= target < len(units):
                        continue
                    unit = units[target]
                    neighbors.append(
                        SearchHit(
                            domain=SearchDomain.MEMORY,
                            source_id=unit.unit_id,
                            note_id=unit.note_id,
                            path=unit.path,
                            line_start=unit.line_start,
                            line_end=unit.line_end,
                            heading_path=unit.heading_path,
                            representation=unit.representation,
                            state=record.state,
                            updated_at=record.updated_at,
                            valid_until=record.valid_until,
                            last_verified_at=record.last_verified_at,
                            priority_hint=(
                                None
                                if record.priority_hint is None
                                else record.priority_hint.value
                            ),
                            superseded_by=record.superseded_by,
                            excerpt=make_excerpt(
                                unit.content,
                                request.query,
                                request.excerpt_chars,
                            ),
                            score=0.0,
                            content_hash=unit.content_hash,
                            document_type="memory_unit",
                            neighbor_of=hit.source_id,
                            neighbor_distance=abs(target - position),
                        )
                    )
            return tuple(neighbors)
        if hit.domain is not SearchDomain.EVIDENCE:
            return ()
        if hit.session_id is None or hit.event_index is None:
            return ()
        documents = self.evidence_index.documents(hit.session_id)
        position = next(
            (
                index
                for index, document in enumerate(documents)
                if document.event_index == hit.event_index
            ),
            None,
        )
        if position is None:
            return ()
        neighbors: list[SearchHit] = []
        for offset in range(1, distance + 1):
            for target in (position - offset, position + offset):
                if not 0 <= target < len(documents):
                    continue
                document = documents[target]
                neighbors.append(
                    SearchHit(
                        domain=SearchDomain.EVIDENCE,
                        source_id=document.source_id,
                        session_id=document.session_id,
                        event_index=document.event_index,
                        line_start=document.line_number,
                        line_end=document.line_number,
                        kind=document.kind,
                        excerpt=make_excerpt(
                            document.content,
                            request.query,
                            request.excerpt_chars,
                        ),
                        score=0.0,
                        content_hash=document.content_hash,
                        document_type="event",
                        parent_source_id=document.source_id,
                        neighbor_of=hit.source_id,
                        neighbor_distance=abs(target - position),
                    )
                )
        return tuple(neighbors)

    def _now(self) -> datetime:
        moment = self._clock()
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise InvalidRecordError("retrieval clock must return timezone-aware time")
        return moment.astimezone(timezone.utc)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.store.workspace.db_path,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection


def _like_prefix(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return escaped + "%"


def _encode_snapshot_cursor(token: int, offset: int) -> int:
    return token * _CURSOR_BASE + offset


def _decode_snapshot_cursor(value: int) -> tuple[int | None, int]:
    if value < _CURSOR_BASE:
        return None, value
    return divmod(value, _CURSOR_BASE)


def _request_signature(request: SearchRequest) -> tuple[object, ...]:
    return (
        request.query,
        request.domain,
        request.limit,
        request.excerpt_chars,
        request.match_mode,
        request.path_prefix,
        request.session_ids,
        request.parent_source_ids,
        request.after,
        request.before,
    )


def _snapshot_bytes(
    rows: tuple[SearchHit, ...],
    diagnostics: tuple[RouteDiagnostic, ...],
) -> int:
    """Estimate the full reachable object graph, excluding allocator overhead."""

    return (
        sum(_object_bytes(hit) for hit in rows)
        + sum(_object_bytes(item) for item in diagnostics)
        + 128
    )


def _object_bytes(value: object, seen: set[int] | None = None) -> int:
    if seen is None:
        seen = set()
    if value is None:
        return 8
    if isinstance(value, bool):
        return 28
    if isinstance(value, (int, float)):
        return 32
    if isinstance(value, str):
        return 49 + len(value.encode("utf-8"))
    if isinstance(value, bytes):
        return 33 + len(value)
    object_id = id(value)
    if object_id in seen:
        return 0
    seen.add(object_id)
    if is_dataclass(value):
        return 64 + sum(
            _object_bytes(field.name)
            + _object_bytes(getattr(value, field.name), seen)
            for field in fields(value)
        )
    if isinstance(value, tuple | list):
        return 56 + sum(_object_bytes(item, seen) for item in value)
    if isinstance(value, dict):
        return 64 + sum(
            _object_bytes(key, seen) + _object_bytes(item, seen)
            for key, item in value.items()
        )
    if isinstance(value, datetime):
        return 64
    return 64 + len(repr(value).encode("utf-8"))


def _is_integrity_database_error(exc: sqlite3.DatabaseError) -> bool:
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    message = str(exc).lower()
    return any(
        marker in message
        for marker in (
            "malformed",
            "not a database",
            "no such table",
            "no such column",
            "schema is corrupt",
        )
    )


def _memory_record_matches_request(
    record: MemoryRecord,
    request: SearchRequest,
) -> bool:
    if request.after is not None and record.updated_at < request.after:
        return False
    if request.before is not None and record.updated_at >= request.before:
        return False
    return request.path_prefix is None or record.path.startswith(
        request.path_prefix
    )


def _memory_unit_matches_request(
    unit: IndexedUnit,
    request: SearchRequest,
) -> bool:
    return request.path_prefix is None or unit.path.startswith(
        request.path_prefix
    )


def _memory_relation_filters(request: SearchRequest) -> tuple[str, ...]:
    filters = [
        "scope",
        "active",
        "not_expired",
        "verification",
        "content_hash",
    ]
    if request.path_prefix is not None:
        filters.append("path_prefix")
    if request.after is not None and request.before is not None:
        filters.append("time_window")
    return tuple(filters)


def _evidence_relation_filters(request: SearchRequest) -> tuple[str, ...]:
    filters = ["scope", "session_parent", "content_hash"]
    if request.session_ids:
        filters.append("session_filter")
    if request.parent_source_ids:
        filters.append("parent_filter")
    if request.after is not None and request.before is not None:
        filters.append("time_window")
    return tuple(filters)


def _heading_relation(
    seed_path: tuple[str, ...],
    candidate_path: tuple[str, ...],
    *,
    depth: int,
) -> tuple[str, int, float, int] | None:
    if not seed_path or seed_path == candidate_path:
        return None
    if (
        len(candidate_path) < len(seed_path)
        and seed_path[: len(candidate_path)] == candidate_path
    ):
        distance = len(seed_path) - len(candidate_path)
        if distance <= depth:
            return ("heading_parent", 0, 1.0 / distance, distance)
    if (
        len(candidate_path) > len(seed_path)
        and candidate_path[: len(seed_path)] == seed_path
    ):
        distance = len(candidate_path) - len(seed_path)
        if distance <= depth:
            return ("heading_child", 2, 0.8 / distance, distance)
    if (
        len(candidate_path) == len(seed_path)
        and candidate_path[:-1] == seed_path[:-1]
        and candidate_path[-1] != seed_path[-1]
    ):
        return ("heading_sibling", 1, 0.7, 1)
    return None


def _relation_score(relation: MemoryRelation) -> float:
    return relation.weight


def _fts_table(query: str, default: str, cjk: str) -> str:
    return cjk if _CJK.search(query) else default


def _source_key(hit: SearchHit) -> tuple[str, str]:
    if hit.domain is SearchDomain.MEMORY:
        return (
            "memory",
            f"{hit.note_id or ''}:{hit.line_start or 0}-{hit.line_end or 0}",
        )
    if hit.session_id is not None and hit.event_index is not None:
        return (
            "evidence-event",
            f"{hit.session_id}#{hit.event_index}",
        )
    if hit.document_type == "element" and hit.element_id:
        return ("evidence-element", hit.element_id)
    return (hit.document_type, hit.source_id)


def _prefer_hit(candidate: SearchHit, existing: SearchHit) -> bool:
    priority = {
        "element": 3,
        "event": 2,
        "memory_unit": 2,
    }
    candidate_priority = priority.get(candidate.document_type, 0)
    existing_priority = priority.get(existing.document_type, 0)
    if candidate_priority != existing_priority:
        return candidate_priority > existing_priority
    return (
        candidate.document_type == "event"
        and candidate.content_start is not None
        and existing.content_start is None
    )


def _group_by_session(hits: tuple[SearchHit, ...]) -> tuple[SearchHit, ...]:
    groups: dict[str, list[SearchHit]] = {}
    order: list[str] = []
    ungrouped: list[SearchHit] = []
    for hit in hits:
        if hit.session_id is None:
            ungrouped.append(hit)
            continue
        if hit.session_id not in groups:
            groups[hit.session_id] = []
            order.append(hit.session_id)
        groups[hit.session_id].append(hit)
    grouped: list[SearchHit] = []
    for session_id in order:
        grouped.extend(
            sorted(
                groups[session_id],
                key=lambda hit: (
                    hit.event_index if hit.event_index is not None else -1,
                    hit.line_start or 0,
                    hit.source_id,
                ),
            )
        )
    return tuple(ungrouped + grouped)


def _select_hits(
    hits: tuple[SearchHit, ...],
    request: SearchRequest,
) -> tuple[SearchHit, ...]:
    terms = query_terms(request.query)
    return tuple(
        sorted(
            hits,
            key=lambda hit: (
                -hit.score,
                -_query_coverage(hit, terms),
                _source_family(hit),
                len(hit.excerpt),
                _source_key(hit),
            ),
        )
    )


def _query_coverage(hit: SearchHit, terms: tuple[str, ...]) -> int:
    if not terms:
        return 0
    text = " ".join(
        value
        for value in (
            hit.excerpt,
            hit.name,
            hit.value,
            hit.path,
            hit.page_title,
            hit.region,
        )
        if value
    ).casefold()
    return sum(1 for term in terms if term.casefold() in text)


def _source_family(hit: SearchHit) -> str:
    return hit.session_id or hit.note_id or hit.path or hit.source_id


def _page(
    rows: tuple[SearchHit, ...],
    request: SearchRequest,
) -> tuple[tuple[SearchHit, ...], int | None]:
    page_end = request.cursor + request.limit
    hits = rows[request.cursor:page_end]
    has_more = len(rows) > page_end
    return hits, page_end if has_more else None

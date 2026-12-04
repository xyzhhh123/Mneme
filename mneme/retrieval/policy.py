"""Bounded retrieval policy shared by lexical, semantic, and neighbors."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta

from ..domain import InvalidRecordError

_LEGACY_CURSOR_LIMIT = 10_000

_ROUTE_NAMES = frozenset(
    {
        "memory_fts",
        "evidence_event_fts",
        "evidence_element_fts",
        "semantic_memory",
        "semantic_evidence",
        "semantic_element",
        "memory_recent",
        "evidence_recent",
        "memory_hierarchy",
        "memory_graph",
        "evidence_hierarchy",
    }
)


@dataclass(frozen=True, slots=True)
class RouteBudget:
    """One named route's candidate budget."""

    route: str
    limit: int

    def __post_init__(self) -> None:
        if not isinstance(self.route, str) or not self.route.strip():
            raise InvalidRecordError("route must be a non-empty string")
        if isinstance(self.limit, bool) or not isinstance(self.limit, int) or self.limit < 1:
            raise InvalidRecordError("route limit must be a positive integer")


@dataclass(frozen=True, slots=True)
class RetrievalPolicy:
    """Operational limits for candidate generation and assembly."""

    rrf_k: int = 60
    candidate_multiplier: int = 5
    minimum_candidates: int = 50
    maximum_candidates: int = 200
    route_budgets: tuple[RouteBudget, ...] = ()
    semantic_query_timeout_seconds: float = 3.0
    semantic_backfill_seconds: float = 2.0
    semantic_backfill_max_documents: int = 32
    semantic_max_documents: int = 100_000
    semantic_max_chars_per_document: int = 12_000
    semantic_embed_batch_size: int = 32
    semantic_concurrency: int = 8
    semantic_max_vector_bytes: int = 64 * 1024 * 1024
    enabled_routes: tuple[str, ...] = tuple(sorted(_ROUTE_NAMES))
    element_followup_limit: int = 8
    semantic_element_limit: int = 8
    semantic_element_parent_limit: int = 8
    semantic_element_document_limit: int = 128
    element_global_fallback: bool = True
    neighbor_limit: int = 0
    neighbor_distance: int = 1
    group_by_session: bool = False
    rerank_enabled: bool = False
    rerank_top_n: int = 50
    rerank_timeout_seconds: float = 1.0
    rerank_weight: float = 0.25
    rerank_fail_open: bool = True
    temporal_enabled: bool = False
    temporal_route_limit: int = 8
    temporal_max_window_days: int = 366
    hierarchy_enabled: bool = False
    graph_enabled: bool = False
    hierarchy_depth: int = 1
    hierarchy_route_limit: int = 8
    graph_route_limit: int = 8
    relation_seed_limit: int = 32

    @classmethod
    def from_mapping(
        cls,
        value: Mapping[str, object] | None,
    ) -> RetrievalPolicy:
        if value is None:
            return cls()
        if not isinstance(value, Mapping):
            raise InvalidRecordError("retrieval_policy must be an object")
        raw_budgets = value.get("route_budgets", {})
        if not isinstance(raw_budgets, Mapping):
            raise InvalidRecordError("route_budgets must be an object")
        budgets = tuple(
            RouteBudget(route=str(route), limit=int(limit))
            for route, limit in raw_budgets.items()
        )
        raw_routes = value.get("enabled_routes")
        if raw_routes is None:
            enabled_routes = tuple(sorted(_ROUTE_NAMES))
        elif isinstance(raw_routes, (list, tuple)) and all(
            isinstance(item, str) for item in raw_routes
        ):
            enabled_routes = tuple(raw_routes)
        else:
            raise InvalidRecordError("enabled_routes must be a string list")
        return cls(
            rrf_k=int(value.get("rrf_k", 60)),
            candidate_multiplier=int(value.get("candidate_multiplier", 5)),
            minimum_candidates=int(value.get("minimum_candidates", 50)),
            maximum_candidates=int(value.get("maximum_candidates", 200)),
            route_budgets=budgets,
            semantic_query_timeout_seconds=float(
                value.get("semantic_query_timeout_seconds", 3.0)
            ),
            semantic_backfill_seconds=float(
                value.get("semantic_backfill_seconds", 2.0)
            ),
            semantic_backfill_max_documents=int(
                value.get("semantic_backfill_max_documents", 32)
            ),
            semantic_max_documents=int(
                value.get("semantic_max_documents", 100_000)
            ),
            semantic_max_chars_per_document=int(
                value.get("semantic_max_chars_per_document", 12_000)
            ),
            semantic_embed_batch_size=int(
                value.get("semantic_embed_batch_size", 32)
            ),
            semantic_concurrency=int(value.get("semantic_concurrency", 8)),
            semantic_max_vector_bytes=int(
                value.get("semantic_max_vector_bytes", 64 * 1024 * 1024)
            ),
            enabled_routes=enabled_routes,
            element_followup_limit=int(
                value.get("element_followup_limit", 8)
            ),
            semantic_element_limit=int(
                value.get("semantic_element_limit", 8)
            ),
            semantic_element_parent_limit=int(
                value.get("semantic_element_parent_limit", 8)
            ),
            semantic_element_document_limit=int(
                value.get("semantic_element_document_limit", 128)
            ),
            element_global_fallback=bool(
                value.get("element_global_fallback", True)
            ),
            neighbor_limit=int(value.get("neighbor_limit", 0)),
            neighbor_distance=int(value.get("neighbor_distance", 1)),
            group_by_session=bool(value.get("group_by_session", False)),
            rerank_enabled=bool(value.get("rerank_enabled", False)),
            rerank_top_n=int(value.get("rerank_top_n", 50)),
            rerank_timeout_seconds=float(
                value.get("rerank_timeout_seconds", 1.0)
            ),
            rerank_weight=float(value.get("rerank_weight", 0.25)),
            rerank_fail_open=bool(value.get("rerank_fail_open", True)),
            temporal_enabled=bool(value.get("temporal_enabled", False)),
            temporal_route_limit=int(value.get("temporal_route_limit", 8)),
            temporal_max_window_days=int(
                value.get("temporal_max_window_days", 366)
            ),
            hierarchy_enabled=bool(value.get("hierarchy_enabled", False)),
            graph_enabled=bool(value.get("graph_enabled", False)),
            hierarchy_depth=int(value.get("hierarchy_depth", 1)),
            hierarchy_route_limit=int(
                value.get("hierarchy_route_limit", 8)
            ),
            graph_route_limit=int(value.get("graph_route_limit", 8)),
            relation_seed_limit=int(value.get("relation_seed_limit", 32)),
        )

    def __post_init__(self) -> None:
        if isinstance(self.rrf_k, bool) or self.rrf_k < 1:
            raise InvalidRecordError("rrf_k must be positive")
        if (
            isinstance(self.candidate_multiplier, bool)
            or self.candidate_multiplier < 1
        ):
            raise InvalidRecordError("candidate_multiplier must be positive")
        if (
            isinstance(self.minimum_candidates, bool)
            or self.minimum_candidates < 1
        ):
            raise InvalidRecordError("minimum_candidates must be positive")
        if (
            isinstance(self.maximum_candidates, bool)
            or self.maximum_candidates < self.minimum_candidates
        ):
            raise InvalidRecordError(
                "maximum_candidates must be at least minimum_candidates"
            )
        if self.maximum_candidates >= _LEGACY_CURSOR_LIMIT:
            raise InvalidRecordError(
                "maximum_candidates must be below the snapshot cursor boundary"
            )
        if not isinstance(self.route_budgets, tuple):
            raise InvalidRecordError("route_budgets must be a tuple")
        if any(not isinstance(item, RouteBudget) for item in self.route_budgets):
            raise InvalidRecordError("route_budgets must contain RouteBudget values")
        route_names = [item.route for item in self.route_budgets]
        if len(route_names) != len(set(route_names)):
            raise InvalidRecordError("route_budgets must not repeat a route")
        for value, name in (
            (self.semantic_query_timeout_seconds, "semantic_query_timeout_seconds"),
            (self.semantic_backfill_seconds, "semantic_backfill_seconds"),
            (self.semantic_backfill_max_documents, "semantic_backfill_max_documents"),
        ):
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
                raise InvalidRecordError(f"{name} must be positive")
        for value, name in (
            (self.semantic_max_documents, "semantic_max_documents"),
            (self.semantic_max_chars_per_document, "semantic_max_chars_per_document"),
            (self.semantic_embed_batch_size, "semantic_embed_batch_size"),
            (self.semantic_concurrency, "semantic_concurrency"),
            (self.element_followup_limit, "element_followup_limit"),
            (self.semantic_element_limit, "semantic_element_limit"),
            (self.semantic_element_parent_limit, "semantic_element_parent_limit"),
            (self.semantic_element_document_limit, "semantic_element_document_limit"),
            (self.neighbor_limit, "neighbor_limit"),
            (self.neighbor_distance, "neighbor_distance"),
            (self.rerank_top_n, "rerank_top_n"),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise InvalidRecordError(f"{name} must be a non-negative integer")
        if (
            isinstance(self.semantic_max_vector_bytes, bool)
            or not isinstance(self.semantic_max_vector_bytes, int)
            or self.semantic_max_vector_bytes < 1
        ):
            raise InvalidRecordError("semantic_max_vector_bytes must be positive")
        if not isinstance(self.group_by_session, bool):
            raise InvalidRecordError("group_by_session must be a boolean")
        if not isinstance(self.element_global_fallback, bool):
            raise InvalidRecordError("element_global_fallback must be a boolean")
        if not isinstance(self.rerank_enabled, bool):
            raise InvalidRecordError("rerank_enabled must be a boolean")
        if not isinstance(self.rerank_fail_open, bool):
            raise InvalidRecordError("rerank_fail_open must be a boolean")
        if (
            not isinstance(self.rerank_timeout_seconds, (int, float))
            or isinstance(self.rerank_timeout_seconds, bool)
            or self.rerank_timeout_seconds <= 0
        ):
            raise InvalidRecordError("rerank_timeout_seconds must be positive")
        if (
            not isinstance(self.rerank_weight, (int, float))
            or isinstance(self.rerank_weight, bool)
            or not 0.0 <= float(self.rerank_weight) <= 1.0
        ):
            raise InvalidRecordError("rerank_weight must be between 0 and 1")
        if self.rerank_enabled and self.rerank_top_n < 1:
            raise InvalidRecordError(
                "rerank_top_n must be positive when reranking is enabled"
            )
        if self.rerank_enabled and self.rerank_top_n > self.maximum_candidates:
            raise InvalidRecordError(
                "rerank_top_n cannot exceed maximum_candidates"
            )
        if not isinstance(self.temporal_enabled, bool):
            raise InvalidRecordError("temporal_enabled must be a boolean")
        if (
            isinstance(self.temporal_route_limit, bool)
            or not isinstance(self.temporal_route_limit, int)
            or self.temporal_route_limit < 1
        ):
            raise InvalidRecordError("temporal_route_limit must be positive")
        if (
            isinstance(self.temporal_max_window_days, bool)
            or not isinstance(self.temporal_max_window_days, int)
            or not 1 <= self.temporal_max_window_days <= 366
        ):
            raise InvalidRecordError(
                "temporal_max_window_days must be between 1 and 366"
            )
        if not isinstance(self.hierarchy_enabled, bool):
            raise InvalidRecordError("hierarchy_enabled must be a boolean")
        if not isinstance(self.graph_enabled, bool):
            raise InvalidRecordError("graph_enabled must be a boolean")
        if (
            isinstance(self.hierarchy_depth, bool)
            or not isinstance(self.hierarchy_depth, int)
            or self.hierarchy_depth < 1
        ):
            raise InvalidRecordError("hierarchy_depth must be positive")
        for value, name in (
            (self.hierarchy_route_limit, "hierarchy_route_limit"),
            (self.graph_route_limit, "graph_route_limit"),
            (self.relation_seed_limit, "relation_seed_limit"),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, int)
                or value < 1
            ):
                raise InvalidRecordError(f"{name} must be positive")
        if self.relation_seed_limit > self.maximum_candidates:
            raise InvalidRecordError(
                "relation_seed_limit cannot exceed maximum_candidates"
            )
        if not isinstance(self.enabled_routes, tuple) or any(
            not isinstance(route, str) for route in self.enabled_routes
        ):
            raise InvalidRecordError("enabled_routes must be a string tuple")
        unknown_routes = set(self.enabled_routes) - _ROUTE_NAMES
        if unknown_routes:
            raise InvalidRecordError(
                "unknown retrieval routes: " + ", ".join(sorted(unknown_routes))
            )

    def budget_for(self, route: str, default: int) -> int:
        for item in self.route_budgets:
            if item.route == route:
                return item.limit
        return default

    def route_enabled(self, route: str) -> bool:
        return route in self.enabled_routes

    def temporal_window(
        self,
        after: datetime | None,
        before: datetime | None,
    ) -> tuple[datetime, datetime] | None:
        if self.temporal_enabled:
            if after is None or before is None:
                return None
            if before - after > timedelta(days=self.temporal_max_window_days):
                return None
        if after is None or before is None:
            return None
        return (after, before)

    def candidate_limit(self, request_limit: int, cursor: int = 0) -> int:
        """Return a stable bounded window; cursor only pages within it."""

        del cursor
        return min(
            self.maximum_candidates,
            max(
                self.minimum_candidates,
                request_limit * self.candidate_multiplier,
            ),
        )

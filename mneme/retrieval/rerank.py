"""Optional bounded reranking after reciprocal-rank fusion."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from ..index import SemanticIndex
from .types import SearchHit

RerankRepresentation = Literal["document", "element"]


@dataclass(frozen=True, slots=True)
class RerankCandidate:
    """One fused hit and the text used for semantic reranking."""

    hit: SearchHit
    text: str
    representation: RerankRepresentation


@dataclass(frozen=True, slots=True)
class RerankOutcome:
    """One semantic score per candidate; `None` preserves the RRF order."""

    scores: tuple[float | None, ...]
    query_embedding_ms: float = 0.0


class CandidateReranker(Protocol):
    """Provider-neutral candidate reranking contract."""

    def rerank(
        self,
        query: str,
        candidates: tuple[RerankCandidate, ...],
        *,
        deadline: float,
        max_backfill: int,
    ) -> RerankOutcome:
        ...


class SemanticCandidateReranker:
    """Rerank selected candidates through the existing semantic index."""

    def __init__(self, semantic_index: SemanticIndex) -> None:
        self.semantic_index = semantic_index

    def rerank(
        self,
        query: str,
        candidates: tuple[RerankCandidate, ...],
        *,
        deadline: float,
        max_backfill: int,
    ) -> RerankOutcome:
        if not candidates:
            return RerankOutcome(())
        scores, stats = self.semantic_index.score_texts_with_stats(
            query,
            tuple(candidate.text for candidate in candidates),
            tuple(candidate.representation for candidate in candidates),
            deadline=deadline,
            max_backfill=max_backfill,
        )
        return RerankOutcome(
            scores=scores,
            query_embedding_ms=stats.query_embedding_ms,
        )


def apply_rerank_scores(
    hits: tuple[SearchHit, ...],
    scores: tuple[float | None, ...],
    *,
    weight: float,
    score_floor: float = 0.0,
) -> tuple[tuple[SearchHit, ...], int]:
    """Blend normalized RRF and semantic scores for the reranked prefix."""

    if len(hits) != len(scores):
        raise ValueError("rerank hits and scores must have equal length")
    if not hits:
        return (), 0
    valid = tuple(
        index
        for index, score in enumerate(scores)
        if score is not None and math.isfinite(score)
    )
    if not valid:
        return hits, 0

    rrf_scores = tuple(hit.score for hit in hits)
    rrf_min = min(rrf_scores)
    rrf_max = max(rrf_scores)
    rrf_span = rrf_max - rrf_min
    normalized_rrf = tuple(
        (
            1.0
            if rrf_span <= 0.0
            else (score - rrf_min) / rrf_span
        )
        for score in rrf_scores
    )

    reranked: list[tuple[int, SearchHit]] = []
    for index, (hit, semantic_score) in enumerate(zip(hits, scores)):
        rrf_score = hit.score
        valid_score = (
            semantic_score is not None
            and math.isfinite(semantic_score)
        )
        semantic_normalized = (
            (max(-1.0, min(1.0, semantic_score)) + 1.0) / 2.0
            if valid_score
            else normalized_rrf[index]
        )
        blended = (
            normalized_rrf[index] * (1.0 - weight)
            + semantic_normalized * weight
        )
        reranked.append(
            (
                index,
                replace(
                    hit,
                    score=score_floor + (
                        blended if valid_score else normalized_rrf[index]
                    ),
                    rrf_score=(
                        rrf_score
                        if hit.rrf_score is None
                        else hit.rrf_score
                    ),
                    rerank_score=semantic_score if valid_score else None,
                    rerank_applied=valid_score,
                ),
            )
        )
    reranked.sort(key=lambda item: (-item[1].score, item[0]))
    return tuple(hit for _, hit in reranked), len(valid)

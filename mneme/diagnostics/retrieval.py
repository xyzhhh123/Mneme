"""Structured runtime status for semantic retrieval."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib

from ..index.semantic import SemanticIndex
from ..retrieval.policy import RetrievalPolicy


@dataclass(frozen=True, slots=True)
class RetrievalRuntimeStatus:
    schema_version: int
    provider_identity: str
    memory_generation: int
    evidence_generation: int
    semantic_epoch: int
    document_vector_generation: int
    pending_vectors: int
    missing_documents: int
    document_space: dict[str, object]
    routes: dict[str, object]

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def retrieval_status(
    semantic_index: SemanticIndex,
    policy: RetrievalPolicy | None = None,
) -> RetrievalRuntimeStatus:
    policy = policy or RetrievalPolicy()
    generation = semantic_index.generation_snapshot()
    return RetrievalRuntimeStatus(
        schema_version=generation.schema_version,
        provider_identity=_safe_provider_identity(semantic_index.identity),
        memory_generation=generation.memory,
        evidence_generation=generation.evidence,
        semantic_epoch=generation.epoch,
        document_vector_generation=semantic_index.vector_generation("document"),
        pending_vectors=semantic_index.pending_count(current_identity=True),
        missing_documents=len(semantic_index.missing_document_hashes()),
        document_space=semantic_index.space_status(),
        routes={
            "enabled": policy.enabled_routes,
            "rerank_enabled": policy.rerank_enabled,
            "temporal_enabled": policy.temporal_enabled,
            "hierarchy_enabled": policy.hierarchy_enabled,
            "graph_enabled": policy.graph_enabled,
            "maximum_candidates": policy.maximum_candidates,
        },
    )


def _safe_provider_identity(identity: str) -> str:
    lowered = identity.lower()
    if "://" in identity or any(
        marker in lowered
        for marker in ("api_key", "authorization", "bearer ", "secret")
    ):
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
        return f"sha256:{digest}"
    return identity

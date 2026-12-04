"""Shared construction helpers for retrieval maintenance commands."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import sys

from ..ai.embeddings import EmbeddingProvider, EmbeddingUnavailable
from ..domain import MemoryScope
from ..index import EvidenceIndex, MemoryIndex, SemanticIndex
from ..storage import MemoryStore, ScopeWorkspace


@dataclass(frozen=True, slots=True)
class IdentityOnlyEmbeddingProvider:
    identity: str

    @property
    def dimensions(self) -> int:
        return 1

    def embed(self, texts, *, timeout_seconds=None):
        del texts, timeout_seconds
        raise EmbeddingUnavailable("identity-only provider cannot embed")

    def embed_query(self, text, *, timeout_seconds=None):
        del text, timeout_seconds
        raise EmbeddingUnavailable("identity-only provider cannot embed")

    def embed_documents(self, texts, *, timeout_seconds=None):
        del texts, timeout_seconds
        raise EmbeddingUnavailable("identity-only provider cannot embed")


def add_scope_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("workspace", type=Path)
    parser.add_argument(
        "--scope",
        choices=[item.value for item in MemoryScope],
        default=MemoryScope.PROJECT.value,
    )
    parser.add_argument("--scope-id")


def build_semantic_index(
    path: Path,
    *,
    scope: str,
    scope_id: str | None,
    provider: EmbeddingProvider,
) -> tuple[MemoryStore, EvidenceIndex, SemanticIndex]:
    workspace = ScopeWorkspace(path)
    store = MemoryStore(
        workspace,
        MemoryScope(scope),
        scope_id or path.resolve().name,
    )
    memory_index = MemoryIndex(workspace)
    evidence_index = EvidenceIndex(workspace)
    semantic_index = SemanticIndex(
        workspace=workspace,
        store=store,
        memory_index=memory_index,
        evidence_index=evidence_index,
        provider=provider,
    )
    return store, evidence_index, semantic_index


def failure_payload(exc: BaseException) -> dict[str, object]:
    retryable = bool(getattr(exc, "retryable", False))
    return {
        "schema_version": 1,
        "status": "busy" if retryable else "error",
        "counts": {},
        "errors": [
            {
                "class": type(exc).__name__,
                "message": str(exc),
                "retryable": retryable,
            }
        ],
        "generation": {},
    }


def emit_failure(*, as_json: bool, exc: BaseException) -> None:
    payload = failure_payload(exc)
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(str(exc), file=sys.stderr)

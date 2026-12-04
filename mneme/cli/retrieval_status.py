"""Print structured semantic retrieval status."""

from __future__ import annotations

import argparse
import json
import sqlite3

from ..diagnostics import retrieval_status
from ..retrieval_errors import RetrievalIntegrityError, SemanticBusy
from .common import (
    IdentityOnlyEmbeddingProvider,
    add_scope_arguments,
    build_semantic_index,
    emit_failure,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mneme-retrieval-status",
        description=(
            "Report semantic document-index generation, budget, and missing "
            "document-vector status."
        ),
    )
    add_scope_arguments(parser)
    parser.add_argument("--provider-identity", required=True)
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        _, _, semantic = build_semantic_index(
            args.workspace,
            scope=args.scope,
            scope_id=args.scope_id,
            provider=IdentityOnlyEmbeddingProvider(args.provider_identity),
        )
        status = retrieval_status(semantic)
    except SemanticBusy as exc:
        emit_failure(as_json=args.json, exc=exc)
        return 2
    except (RetrievalIntegrityError, sqlite3.DatabaseError) as exc:
        emit_failure(as_json=args.json, exc=exc)
        return 3

    payload = {
        "schema_version": status.schema_version,
        "status": "ok",
        "counts": {
            "pending_vectors": status.pending_vectors,
            "missing_documents": status.missing_documents,
            "document_space_bytes": status.document_space.get("bytes", 0),
        },
        "errors": [],
        "generation": {
            "memory": status.memory_generation,
            "evidence": status.evidence_generation,
            "semantic_epoch": status.semantic_epoch,
            "document_vectors": status.document_vector_generation,
        },
        "provider_identity": status.provider_identity,
        "routes": status.routes,
        "document_space": status.document_space,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        for key, value in payload.items():
            print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

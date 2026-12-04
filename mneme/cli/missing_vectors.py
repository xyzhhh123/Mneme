"""Count facts missing from the semantic document vector store."""

from __future__ import annotations

import argparse
import json
import sqlite3
from dataclasses import asdict

from ..retrieval_errors import RetrievalIntegrityError, SemanticBusy
from .common import (
    IdentityOnlyEmbeddingProvider,
    add_scope_arguments,
    build_semantic_index,
    emit_failure,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mneme-missing-vectors",
        description=(
            "Count missing semantic document vectors for memory units and "
            "evidence-event windows."
        ),
        epilog=(
            "Query-scoped semantic_element vectors are built on demand and are "
            "not included in this count."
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
        missing = semantic.missing_document_hashes()
    except SemanticBusy as exc:
        emit_failure(as_json=args.json, exc=exc)
        return 2
    except (RetrievalIntegrityError, sqlite3.DatabaseError) as exc:
        emit_failure(as_json=args.json, exc=exc)
        return 3

    payload = {
        "schema_version": 1,
        "status": "missing" if missing else "ok",
        "counts": {"documents": len(missing)},
        "generation": asdict(semantic.generation_snapshot()),
        "errors": [],
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(f"missing document vectors: {len(missing)}")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())

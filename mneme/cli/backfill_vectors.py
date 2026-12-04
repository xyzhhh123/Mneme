"""Backfill missing semantic document vectors."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from dataclasses import asdict

from ..ai.embeddings import OpenAICompatEmbeddingProvider
from ..retrieval_errors import RetrievalIntegrityError, SemanticBusy
from .common import add_scope_arguments, build_semantic_index, emit_failure


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mneme-backfill-vectors",
        description=(
            "Backfill missing semantic document vectors for memory units and "
            "evidence-event windows."
        ),
        epilog=(
            "Query-scoped semantic_element vectors are not stored by this "
            "command."
        ),
    )
    add_scope_arguments(parser)
    parser.add_argument("--model", required=True)
    parser.add_argument("--dimensions", type=int, required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--api-key", default=os.getenv("MNEME_EMBEDDING_API_KEY"))
    parser.add_argument("--batch", type=int, default=32)
    parser.add_argument("--deadline-seconds", type=float, default=300.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    provider = OpenAICompatEmbeddingProvider(
        model=args.model,
        dimensions=args.dimensions,
        base_url=args.base_url,
        api_key=args.api_key,
    )
    try:
        _, _, semantic = build_semantic_index(
            args.workspace,
            scope=args.scope,
            scope_id=args.scope_id,
            provider=provider,
        )
        if args.dry_run:
            completed = 0
            remaining = len(semantic.missing_document_hashes())
            errors = []
        else:
            result = semantic.backfill_documents_with_report(
                batch_size=args.batch,
                deadline_seconds=args.deadline_seconds,
            )
            completed = result.completed
            remaining = len(semantic.missing_document_hashes())
            errors = [
                {"content_hash": content_hash, "reason": reason}
                for content_hash, reason in sorted(result.failed.items())
            ]
    except SemanticBusy as exc:
        emit_failure(as_json=args.json, exc=exc)
        return 2
    except (RetrievalIntegrityError, sqlite3.DatabaseError) as exc:
        emit_failure(as_json=args.json, exc=exc)
        return 3

    payload = {
        "schema_version": 1,
        "status": (
            "ok"
            if remaining == 0
            else ("dry-run" if args.dry_run else "partial")
        ),
        "counts": {"completed": completed, "remaining": remaining},
        "generation": asdict(semantic.generation_snapshot()),
        "errors": errors,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        print(f"backfilled={completed} remaining={remaining}")
    return 0 if remaining == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

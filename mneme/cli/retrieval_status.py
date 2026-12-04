"""Print structured semantic retrieval status."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys

from ..diagnostics import retrieval_status
from ..retrieval_errors import RetrievalIntegrityError, SemanticBusy
from .common import (
    IdentityOnlyEmbeddingProvider,
    add_scope_arguments,
    build_semantic_index,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mneme-retrieval-status")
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
        print(str(exc), file=sys.stderr)
        return 2
    except (RetrievalIntegrityError, sqlite3.DatabaseError) as exc:
        print(str(exc), file=sys.stderr)
        return 3

    payload = status.as_dict()
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    else:
        for key, value in payload.items():
            print(f"{key}: {value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

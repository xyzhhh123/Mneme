"""Prepare a deterministic LongMemEval-V2 text-only evaluation slice.

The selector hashes question IDs within each domain and question type. It does
not inspect questions, answers, or trajectories, so the resulting slice is
reproducible without hand-picking favorable examples.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--questions", type=Path, required=True)
    parser.add_argument("--haystack", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--per-group", type=int, default=5)
    parser.add_argument(
        "--limit",
        type=int,
        help="Select a deterministic global smoke subset instead of per-group quotas.",
    )
    parser.add_argument(
        "--domain",
        choices=("enterprise", "web"),
        help="Restrict deterministic selection to one benchmark domain.",
    )
    parser.add_argument("--seed", default="mneme-lme-2026-text-only-v1")
    parser.add_argument(
        "--exclude-manifest",
        type=Path,
        action="append",
        default=[],
        help="Question IDs listed in this slice manifest are excluded.",
    )
    parser.add_argument(
        "--allow-partial-groups",
        action="store_true",
        help="Select all remaining questions when a group has fewer than requested.",
    )
    parser.add_argument(
        "--trajectories",
        type=Path,
        help="Optional JSONL trajectory pool to prune to the selected haystack union.",
    )
    return parser.parse_args()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json_records(path: Path) -> list[dict[str, Any]]:
    if path.suffix.lower() == ".jsonl":
        records: list[dict[str, Any]] = []
        with path.open(encoding="utf-8") as handle:
            for line_number, line in enumerate(handle, 1):
                if not line.strip():
                    continue
                value = json.loads(line)
                if not isinstance(value, dict):
                    raise ValueError(
                        f"{path}:{line_number} must contain a JSON object"
                    )
                records.append(value)
        return records

    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, list) or not all(
        isinstance(record, dict) for record in value
    ):
        raise ValueError(f"{path} must contain a JSON object array")
    return value


def stable_rank(seed: str, question: dict[str, Any]) -> str:
    identity = "\0".join(
        [
            seed,
            str(question["domain"]),
            str(question["question_type"]),
            str(question["id"]),
        ]
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def write_questions(path: Path, questions: Iterable[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for question in questions:
            handle.write(
                json.dumps(
                    question,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
            handle.write("\n")


def prune_trajectories(
    *,
    source: Path,
    destination: Path,
    selected_ids: set[str],
) -> dict[str, Any]:
    seen: set[str] = set()
    count = 0
    with source.open(encoding="utf-8") as source_handle, destination.open(
        "w",
        encoding="utf-8",
        newline="\n",
    ) as destination_handle:
        for line_number, line in enumerate(source_handle, 1):
            if not line.strip():
                continue
            trajectory = json.loads(line)
            if not isinstance(trajectory, dict):
                raise ValueError(
                    f"{source}:{line_number} must contain a JSON object"
                )
            trajectory_id = trajectory.get("id")
            if not isinstance(trajectory_id, str) or not trajectory_id:
                raise ValueError(
                    f"{source}:{line_number} has an invalid trajectory id"
                )
            if trajectory_id not in selected_ids:
                continue
            if trajectory_id in seen:
                raise ValueError(
                    f"{source}:{line_number} duplicates trajectory {trajectory_id}"
                )
            destination_handle.write(
                json.dumps(
                    trajectory,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
            destination_handle.write("\n")
            seen.add(trajectory_id)
            count += 1

    missing = sorted(selected_ids - seen)
    if missing:
        raise ValueError(
            "The trajectory pool is missing selected IDs: " + ", ".join(missing[:20])
        )
    return {
        "source": str(source.resolve()),
        "path": str(destination.resolve()),
        "trajectory_count": count,
        "bytes": destination.stat().st_size,
        "sha256": sha256_file(destination),
    }


def main() -> None:
    args = parse_args()
    if args.per_group < 1:
        raise SystemExit("--per-group must be positive")
    if args.limit is not None and args.limit < 1:
        raise SystemExit("--limit must be positive")

    questions = read_json_records(args.questions)
    haystack = json.loads(args.haystack.read_text(encoding="utf-8"))
    if not isinstance(haystack, dict):
        raise SystemExit("haystack must be a JSON object")

    excluded_ids: set[str] = set()
    excluded_manifests: list[dict[str, Any]] = []
    for raw_path in args.exclude_manifest:
        path = raw_path.expanduser().resolve()
        payload = json.loads(path.read_text(encoding="utf-8"))
        ids = payload.get("question_ids") if isinstance(payload, dict) else None
        if not isinstance(ids, list) or not all(isinstance(item, str) for item in ids):
            raise SystemExit(f"invalid question_ids in manifest: {path}")
        excluded_ids.update(ids)
        excluded_manifests.append(
            {
                "path": str(path),
                "sha256": sha256_file(path),
                "question_count": len(ids),
            }
        )

    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for question in questions:
        question_id = question.get("id")
        domain = question.get("domain")
        question_type = question.get("question_type")
        if not all(
            isinstance(value, str) and value
            for value in (question_id, domain, question_type)
        ):
            raise SystemExit(f"question has invalid identity fields: {question_id!r}")
        if question.get("image") is not None:
            continue
        if question_id in excluded_ids:
            continue
        if question_id not in haystack:
            raise SystemExit(f"missing haystack for question {question_id}")
        if args.domain is not None and domain != args.domain:
            continue
        groups[(domain, question_type)].append(question)

    selected: list[dict[str, Any]] = []
    group_manifest: list[dict[str, Any]] = []
    if args.limit is not None:
        candidates = [
            question
            for group in groups.values()
            for question in group
        ]
        selected = sorted(
            candidates,
            key=lambda item: stable_rank(args.seed, item),
        )[: args.limit]
        selected_counts: dict[tuple[str, str], int] = defaultdict(int)
        for question in selected:
            selected_counts[
                (str(question["domain"]), str(question["question_type"]))
            ] += 1
        group_manifest = [
            {
                "domain": domain,
                "question_type": question_type,
                "available": len(group),
                "selected": selected_counts[(domain, question_type)],
                "ids": [
                    str(item["id"])
                    for item in group
                    if str(item["id"])
                    in {
                        str(selected_item["id"])
                        for selected_item in selected
                    }
                ],
            }
            for (domain, question_type), group in sorted(groups.items())
            if selected_counts[(domain, question_type)]
        ]
    else:
        for (domain, question_type), group in sorted(groups.items()):
            ranked = sorted(group, key=lambda item: stable_rank(args.seed, item))
            chosen = ranked[: args.per_group]
            if not chosen:
                continue
            if len(chosen) < args.per_group and not args.allow_partial_groups:
                raise SystemExit(
                    f"{domain}/{question_type} has only {len(chosen)} text questions; "
                    f"requested {args.per_group}"
                )
            selected.extend(chosen)
            group_manifest.append(
                {
                    "domain": domain,
                    "question_type": question_type,
                    "available": len(group),
                    "selected": len(chosen),
                    "ids": [str(item["id"]) for item in chosen],
                }
            )

    selected.sort(key=lambda item: (str(item["domain"]), str(item["id"])))
    domains = sorted({str(item["domain"]) for item in selected})
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    selected_haystack = {
        str(question["id"]): list(haystack[str(question["id"])])
        for question in selected
    }
    write_questions(output_dir / "questions.jsonl", selected)
    (output_dir / "haystack.json").write_text(
        json.dumps(selected_haystack, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )

    domain_manifests: dict[str, Any] = {}
    for domain in domains:
        domain_questions = [
            question for question in selected if str(question["domain"]) == domain
        ]
        domain_dir = output_dir / domain
        domain_dir.mkdir(exist_ok=True)
        write_questions(domain_dir / "questions.jsonl", domain_questions)
        domain_haystack = {
            str(question["id"]): list(haystack[str(question["id"])])
            for question in domain_questions
        }
        haystack_path = domain_dir / "haystack.json"
        haystack_path.write_text(
            json.dumps(domain_haystack, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        domain_manifests[domain] = {
            "question_count": len(domain_questions),
            "haystack_sha256": sha256_file(haystack_path),
        }

    selected_trajectory_ids = {
        trajectory_id
        for trajectory_ids in selected_haystack.values()
        for trajectory_id in trajectory_ids
    }
    pruned_manifest = None
    if args.trajectories is not None:
        pruned_manifest = prune_trajectories(
            source=args.trajectories.resolve(),
            destination=output_dir / "trajectories.jsonl",
            selected_ids=selected_trajectory_ids,
        )

    manifest = {
        "created_at_utc": datetime.now(UTC).isoformat(),
        "seed": args.seed,
        "per_group": args.per_group,
        "limit": args.limit,
        "domain_filter": args.domain,
        "source_questions": str(args.questions.resolve()),
        "source_questions_sha256": sha256_file(args.questions),
        "source_haystack": str(args.haystack.resolve()),
        "source_haystack_sha256": sha256_file(args.haystack),
        "question_count": len(selected),
        "text_only": True,
        "excluded_image_question_count": sum(
            question.get("image") is not None for question in questions
        ),
        "excluded_manifest_count": len(excluded_ids),
        "excluded_manifests": excluded_manifests,
        "question_ids": [str(question["id"]) for question in selected],
        "selected_trajectory_union_count": len(selected_trajectory_ids),
        "groups": group_manifest,
        "domains": domain_manifests,
        "pruned_trajectories": pruned_manifest,
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "output_dir": str(output_dir),
                "question_count": len(selected),
                "groups": len(group_manifest),
                "domains": domains,
                "trajectory_union_count": len(selected_trajectory_ids),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

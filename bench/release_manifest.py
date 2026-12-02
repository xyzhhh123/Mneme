"""Build a reproducible release manifest for the accepted Mneme pipeline."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--slice-manifest", type=Path, action="append", required=True)
    parser.add_argument("--run-dir", type=Path, action="append", default=[])
    parser.add_argument(
        "--code-root",
        type=Path,
        action="append",
        default=[],
        help="Runtime source roots scanned for benchmark question-ID leakage.",
    )
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return payload


def runtime_sources(roots: Iterable[Path]) -> tuple[Path, ...]:
    sources: list[Path] = []
    for root in roots:
        for path in root.rglob("*.py"):
            relative = path.relative_to(root)
            if any(
                part in {"tests", "__pycache__", "node_modules", "runs"}
                or part.startswith(".")
                for part in relative.parts[:-1]
            ):
                continue
            sources.append(path)
    return tuple(sorted(set(sources)))


def leakage_violations(
    question_ids: Iterable[str],
    sources: Iterable[Path],
) -> tuple[dict[str, object], ...]:
    identifiers = tuple(dict.fromkeys(str(item) for item in question_ids))
    violations: list[dict[str, object]] = []
    for source in sources:
        text = source.read_text(encoding="utf-8", errors="replace")
        matched = [
            identifier
            for identifier in identifiers
            if re.search(rf"(?<![0-9A-Za-z]){re.escape(identifier)}(?![0-9A-Za-z])", text)
        ]
        if matched:
            violations.append(
                {
                    "path": str(source),
                    "question_ids": matched,
                }
            )
    return tuple(violations)


def git_identity(root: Path) -> dict[str, object]:
    try:
        commit = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return {"commit": None, "dirty": None, "status_count": None}
    return {
        "commit": commit,
        "dirty": bool(status),
        "status_count": len(status),
    }


def run_identity(run_dir: Path) -> dict[str, Any]:
    payload: dict[str, Any] = {"path": str(run_dir)}
    args_path = run_dir / "run_args.json"
    metrics_path = run_dir / "aggregated_metrics.json"
    if args_path.is_file():
        args = load_json(args_path)
        payload["args"] = {
            key: args.get(key)
            for key in (
                "domain",
                "model",
                "temperature",
                "top_p",
                "top_k",
                "max_completion_tokens",
                "memory_context_max_tokens",
                "reader_enable_thinking",
                "memory_config_path",
                "load_memory_dir",
                "prompt_build_max_workers",
                "reader_max_concurrent_requests",
            )
        }
    if metrics_path.is_file():
        payload["metrics"] = load_json(metrics_path)
    return payload


def build_manifest(
    *,
    config: Path,
    slice_manifests: tuple[Path, ...],
    run_dirs: tuple[Path, ...],
    code_roots: tuple[Path, ...],
) -> dict[str, Any]:
    slices = tuple(load_json(path) for path in slice_manifests)
    question_ids = tuple(
        dict.fromkeys(
            str(question_id)
            for manifest in slices
            for question_id in manifest.get("question_ids", ())
        )
    )
    sources = runtime_sources(code_roots)
    config_payload = load_json(config)
    route_policy = (
        config_payload.get("memory_params", {}).get("retrieval_policy", {})
        if isinstance(config_payload.get("memory_params"), dict)
        else {}
    )
    embedding = (
        config_payload.get("memory_params", {}).get("embedding")
        if isinstance(config_payload.get("memory_params"), dict)
        else None
    )
    violations = leakage_violations(question_ids, sources)
    return {
        "created_at_utc": datetime.now(UTC).isoformat(),
        "git": git_identity(Path.cwd()),
        "config": {
            "path": str(config.resolve()),
            "sha256": sha256_file(config),
            "route_policy": route_policy,
            "embedding_enabled": embedding is not None,
            "provider_disabled_fallback": "lexical_only",
        },
        "slices": [
            {
                "path": str(path.resolve()),
                "sha256": sha256_file(path),
                "question_count": manifest.get("question_count"),
                "question_ids": manifest.get("question_ids", []),
                "trajectory_sha256": (
                    manifest.get("pruned_trajectories", {}).get("sha256")
                    if isinstance(manifest.get("pruned_trajectories"), dict)
                    else None
                ),
            }
            for path, manifest in zip(slice_manifests, slices, strict=True)
        ],
        "runs": [run_identity(path.resolve()) for path in run_dirs],
        "runtime_code": [
            {
                "path": str(path.resolve()),
                "sha256": sha256_file(path),
            }
            for path in sources
        ],
        "leakage_violations": list(violations),
        "leakage_clean": not violations,
    }


def main() -> None:
    args = parse_args()
    manifest = build_manifest(
        config=args.config,
        slice_manifests=tuple(args.slice_manifest),
        run_dirs=tuple(args.run_dir),
        code_roots=tuple(args.code_root)
        or (Path("mneme"), Path("bench")),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "leakage_clean": manifest["leakage_clean"],
                "leakage_violations": len(manifest["leakage_violations"]),
                "runtime_code_files": len(manifest["runtime_code"]),
                "output": str(args.output.resolve()),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()

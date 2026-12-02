from pathlib import Path

from bench.release_manifest import (
    build_manifest,
    leakage_violations,
    runtime_sources,
)


def write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def test_release_manifest_records_identity_and_clean_code(tmp_path: Path) -> None:
    config = tmp_path / "config.json"
    slice_manifest = tmp_path / "slice.json"
    code = tmp_path / "runtime" / "policy.py"
    write(
        config,
        '{"memory_params":{"retrieval_policy":{"enabled_routes":["memory_fts"]}}}',
    )
    write(
        slice_manifest,
        '{"question_count":1,"question_ids":["abc123"],'
        '"pruned_trajectories":{"sha256":"deadbeef"}}',
    )
    write(code, "def search(query):\n    return query\n")

    manifest = build_manifest(
        config=config,
        slice_manifests=(slice_manifest,),
        run_dirs=(),
        code_roots=(code.parents[1],),
    )

    assert manifest["leakage_clean"] is True
    assert manifest["config"]["provider_disabled_fallback"] == "lexical_only"
    assert manifest["slices"][0]["trajectory_sha256"] == "deadbeef"
    assert len(manifest["runtime_code"]) == 1


def test_release_manifest_detects_question_id_leakage(tmp_path: Path) -> None:
    leaked = tmp_path / "leaked.py"
    write(leaked, 'SPECIAL_QUESTION = "abc123"\n')

    violations = leakage_violations(("abc123",), (leaked,))

    assert violations == (
        {
            "path": str(leaked),
            "question_ids": ["abc123"],
        },
    )


def test_runtime_sources_skip_environment_and_run_artifacts(
    tmp_path: Path,
) -> None:
    active = tmp_path / "bench" / "runner.py"
    ignored = (
        tmp_path / "bench" / ".venv" / "site-packages" / "dependency.py",
        tmp_path / "bench" / "runs" / "old.py",
        tmp_path / "bench" / "tests" / "test_runner.py",
    )
    for path in (active, *ignored):
        write(path, "VALUE = 1\n")

    assert runtime_sources((tmp_path / "bench",)) == (active,)

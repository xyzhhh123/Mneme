import os
from pathlib import Path
from types import SimpleNamespace

from bench.run_lme_parallel import (
    Job,
    build_command,
    configure_temp_environment,
    memory_state_ready,
    promote_memory_cache,
    resolve_memory_cache_state,
)


def test_configure_temp_environment_moves_caches_off_system_drive(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("TEMP", "C:/Windows/Temp")
    monkeypatch.setenv("TMP", "C:/Windows/Temp")

    paths = configure_temp_environment(tmp_path / "scratch")

    assert os.environ["TEMP"] == str(paths["temp"])
    assert os.environ["TMP"] == str(paths["temp"])
    assert os.environ["TMPDIR"] == str(paths["temp"])
    assert os.environ["SQLITE_TMPDIR"] == str(paths["temp"])
    assert os.environ["HF_HOME"] == str(paths["huggingface"])
    assert paths["temp"].is_dir()


def test_promote_memory_cache_publishes_one_stable_copy(tmp_path: Path) -> None:
    output_dir = tmp_path / "run" / "mneme-domain"
    state = output_dir / "memory_state"
    (state / "workspace" / ".meta").mkdir(parents=True)
    (state / "memory_config.json").write_text("{}\n", encoding="utf-8")
    (state / "workspace" / ".meta" / "memory.sqlite").write_bytes(b"sqlite")
    cache_dir = tmp_path / ".memory-cache" / "mneme-domain-key"
    job = Job(
        label="mneme",
        domain="domain",
        config=tmp_path / "config.json",
        output_dir=output_dir,
        memory_cache_dir=cache_dir,
    )

    assert memory_state_ready(output_dir)
    promote_memory_cache(job, cache_root=cache_dir.parent)

    assert memory_state_ready(cache_dir)
    assert job.memory_cache_load_dir == cache_dir / "memory_state"
    assert (cache_dir / "cache_manifest.json").is_file()


def test_build_command_loads_cache_without_requesting_another_build(
    tmp_path: Path,
) -> None:
    state = tmp_path / "cache" / "memory_state"
    state.mkdir(parents=True)
    args = SimpleNamespace(
        python=tmp_path / "python.exe",
        wrapper=tmp_path / "wrapper.py",
        repo=tmp_path / "repo",
        trajectories=tmp_path / "trajectories.jsonl",
        output_root=tmp_path,
        memory_cache_prefix=None,
        memory_cache_label="mneme",
        model="fake",
        base_url="https://example.invalid/v1",
        api_key_env="OPENAI_API_KEY",
        max_completion_tokens=1024,
        memory_context_max_tokens=200000,
        prompt_build_max_workers=1,
        reader_max_concurrent_requests=1,
        timeout_seconds=10,
        no_reader_thinking=True,
        skip_evaluation=False,
    )
    job = Job(
        label="mneme",
        domain="domain",
        config=tmp_path / "config.json",
        output_dir=tmp_path / "output",
        memory_cache_load_dir=state,
    )

    command = build_command(
        args,
        job,
        questions_path=tmp_path / "questions.jsonl",
        haystack_path=tmp_path / "haystack.json",
    )

    load_index = command.index("--load-memory-dir")
    assert command[load_index + 1] == str(state)
    assert "--save-memory" not in command


def test_resolve_memory_cache_state_accepts_legacy_exact_run(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / "legacy-run" / "memory_state"
    (legacy / "workspace" / ".meta").mkdir(parents=True)
    (legacy / "memory_config.json").write_text("{}\n", encoding="utf-8")
    (legacy / "workspace" / ".meta" / "memory.sqlite").write_bytes(b"sqlite")

    resolved = resolve_memory_cache_state(
        tmp_path,
        "legacy-run",
        "mneme",
        "web",
    )

    assert resolved == legacy

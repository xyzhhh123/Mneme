"""Run independent LongMemEval-V2 jobs with bounded concurrency.

This runner only changes scheduling and observability. Each benchmark process
keeps its own output directory and calls the official harness through the thin
transport wrapper.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


TRANSPORT_FAILURE = re.compile(
    r"(APIConnectionError|APITimeoutError|ConnectError|ConnectionError|"
    r"Connection reset|ReadTimeout|RemoteProtocolError|ServiceUnavailable|"
    r"Too Many Requests|rate limit|429|temporary failure|timed out|"
    r"Model returned empty text)",
    re.IGNORECASE,
)


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--runtime-root", type=Path, required=True)
    parser.add_argument("--trajectories", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--run-prefix", required=True)
    parser.add_argument(
        "--config",
        action="append",
        required=True,
        metavar="LABEL=PATH",
        help="Benchmark memory config; may be repeated.",
    )
    parser.add_argument(
        "--domain",
        action="append",
        default=[],
        help="Domain to run; defaults to all runtime-root subdirectories.",
    )
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument(
        "--wrapper",
        type=Path,
        default=Path(__file__).with_name("run_lme_harness.py"),
    )
    parser.add_argument("--model", default="deepseek-v4.1-flash")
    parser.add_argument(
        "--base-url",
        default="https://opencode.ai/inference/go/v1",
    )
    parser.add_argument("--api-key-env", default="OPENAI_API_KEY")
    parser.add_argument(
        "--env-file",
        type=Path,
        help="Optional local env file; defaults to .env.local beside the repo.",
    )
    parser.add_argument("--max-completion-tokens", type=int, default=8192)
    parser.add_argument("--memory-context-max-tokens", type=int, default=200000)
    parser.add_argument("--prompt-build-max-workers", type=int, default=4)
    parser.add_argument("--reader-max-concurrent-requests", type=int, default=2)
    parser.add_argument("--timeout-seconds", type=float, default=43200.0)
    parser.add_argument("--max-parallel", type=int, default=2)
    parser.add_argument("--max-transport-retries", type=int, default=1)
    parser.add_argument("--minimum-free-gib", type=float, default=0.75)
    parser.add_argument("--poll-seconds", type=float, default=10.0)
    parser.add_argument(
        "--memory-cache-prefix",
        help=(
            "Load a saved memory_state from an earlier run prefix. "
            "The source path is <output-root>/<prefix>-<label>-<domain>/memory_state."
        ),
    )
    parser.add_argument(
        "--memory-cache-root",
        type=Path,
        help=(
            "Stable automatic memory cache root. Defaults to "
            "<output-root>/.memory-cache."
        ),
    )
    parser.add_argument(
        "--scratch-root",
        type=Path,
        help=(
            "Root for child-process temporary and package caches. Defaults to "
            "<output-root>/.scratch/<run-prefix>."
        ),
    )
    parser.add_argument(
        "--memory-cache-label",
        default="mneme",
        help="Config label whose memory state is saved or loaded.",
    )
    parser.add_argument(
        "--skip-evaluation",
        action="store_true",
        help="Build and save memory, then skip prompt construction and evaluation.",
    )
    parser.add_argument(
        "--no-reader-thinking",
        action="store_true",
        help="Disable the official reader thinking flag for an explicitly matched run.",
    )
    return parser.parse_args()


def parse_configs(raw_configs: list[str]) -> list[tuple[str, Path]]:
    configs: list[tuple[str, Path]] = []
    labels: set[str] = set()
    for raw in raw_configs:
        label, separator, raw_path = raw.partition("=")
        if not separator or not label or not raw_path:
            raise SystemExit(f"invalid --config value: {raw!r}")
        if label in labels:
            raise SystemExit(f"duplicate config label: {label}")
        path = Path(raw_path).expanduser().resolve()
        if not path.is_file():
            raise SystemExit(f"config does not exist: {path}")
        labels.add(label)
        configs.append((label, path))
    return configs


def free_memory_gib() -> float:
    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_ulong),
            ("memory_load", ctypes.c_ulong),
            ("total_physical", ctypes.c_ulonglong),
            ("available_physical", ctypes.c_ulonglong),
            ("total_page_file", ctypes.c_ulonglong),
            ("available_page_file", ctypes.c_ulonglong),
            ("total_virtual", ctypes.c_ulonglong),
            ("available_virtual", ctypes.c_ulonglong),
            ("available_extended_virtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatus()
    status.length = ctypes.sizeof(MemoryStatus)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return -1.0
    return status.available_physical / (1024**3)


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def load_env_file(path: Path) -> dict[str, str]:
    """Load simple KEY=VALUE entries without overriding the parent env."""

    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not key:
            continue
        values[key] = value
        os.environ.setdefault(key, value)
    return values


def configure_temp_environment(root: Path) -> dict[str, Path]:
    """Keep Python, SQLite, and model libraries off the system drive."""

    paths = {
        "temp": root / "tmp",
        "cache": root / "cache",
        "pycache": root / "pycache",
        "pip": root / "pip",
        "uv": root / "uv",
        "huggingface": root / "huggingface",
        "torch": root / "torch",
        "matplotlib": root / "matplotlib",
    }
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=True)
    environment = {
        "TEMP": paths["temp"],
        "TMP": paths["temp"],
        "TMPDIR": paths["temp"],
        "SQLITE_TMPDIR": paths["temp"],
        "XDG_CACHE_HOME": paths["cache"],
        "PYTHONPYCACHEPREFIX": paths["pycache"],
        "PIP_CACHE_DIR": paths["pip"],
        "UV_CACHE_DIR": paths["uv"],
        "HF_HOME": paths["huggingface"],
        "TORCH_HOME": paths["torch"],
        "MPLCONFIGDIR": paths["matplotlib"],
    }
    for name, path in environment.items():
        os.environ[name] = str(path)
    return paths


def _update_file_digest(digest: Any, path: Path, *, content: bool) -> None:
    stat = path.stat()
    digest.update(str(path.resolve()).encode("utf-8"))
    digest.update(str(stat.st_size).encode("ascii"))
    digest.update(str(stat.st_mtime_ns).encode("ascii"))
    if not content:
        return
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)


def memory_cache_key(
    *,
    repo: Path,
    label: str,
    domain: str,
    config: Path,
    questions_path: Path,
    haystack_path: Path,
    trajectories: Path,
    model: str,
) -> str:
    """Fingerprint only inputs that can change persisted memory content."""

    digest = hashlib.sha256()
    digest.update(b"mneme-memory-cache-v1\0")
    digest.update(label.encode("utf-8"))
    digest.update(domain.encode("utf-8"))
    digest.update(model.encode("utf-8"))
    for path in (questions_path, haystack_path):
        _update_file_digest(digest, path, content=True)
    config_payload = json.loads(config.read_text(encoding="utf-8"))
    if isinstance(config_payload, dict):
        params = config_payload.get("memory_params")
        if isinstance(params, dict):
            params = dict(params)
            params.pop("embedding", None)
            params.pop("retrieval_policy", None)
            config_payload = dict(config_payload)
            config_payload["memory_params"] = params
    digest.update(
        json.dumps(
            config_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    _update_file_digest(digest, trajectories, content=False)

    build_roots = (
        repo / "mneme" / "ai",
        repo / "mneme" / "domain",
        repo / "mneme" / "dreaming",
        repo / "mneme" / "index",
        repo / "mneme" / "storage",
    )
    build_files = [repo / "mneme" / "core.py", repo / "bench" / "lme_memory_mneme.py"]
    for root in build_roots:
        build_files.extend(sorted(root.rglob("*.py")))
    for path in sorted(set(build_files)):
        _update_file_digest(digest, path, content=True)
    return digest.hexdigest()


def memory_state_ready(directory: Path) -> bool:
    state = directory / "memory_state"
    return (
        (state / "memory_config.json").is_file()
        and (state / "workspace" / ".meta" / "memory.sqlite").is_file()
    )


def resolve_memory_cache_state(
    output_root: Path,
    prefix: str,
    label: str,
    domain: str,
) -> Path:
    """Accept both a legacy exact run directory and the current cache layout."""

    exact_run = output_root / prefix
    if memory_state_ready(exact_run):
        return exact_run / "memory_state"
    return output_root / f"{prefix}-{label}-{domain}" / "memory_state"


@dataclass
class Job:
    label: str
    domain: str
    config: Path
    attempt: int = 0
    status: str = "pending"
    output_dir: Path | None = None
    process: subprocess.Popen[bytes] | None = None
    stdout_path: Path | None = None
    stderr_path: Path | None = None
    stdout_handle: Any = None
    stderr_handle: Any = None
    pid: int | None = None
    returncode: int | None = None
    started_at: str | None = None
    finished_at: str | None = None
    failure_kind: str | None = None
    memory_cache_dir: Path | None = None
    memory_cache_load_dir: Path | None = None

    @property
    def run_label(self) -> str:
        suffix = "" if self.attempt == 0 else f"-retry{self.attempt}"
        return f"{self.label}-{self.domain}{suffix}"

    def state(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "domain": self.domain,
            "config": str(self.config),
            "attempt": self.attempt,
            "status": self.status,
            "output_dir": str(self.output_dir) if self.output_dir else None,
            "pid": self.pid,
            "returncode": self.returncode,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "failure_kind": self.failure_kind,
            "memory_cache_dir": (
                str(self.memory_cache_dir) if self.memory_cache_dir else None
            ),
            "memory_cache_hit": (
                str(self.memory_cache_load_dir)
                if self.memory_cache_load_dir
                else None
            ),
            "stdout_path": str(self.stdout_path) if self.stdout_path else None,
            "stderr_path": str(self.stderr_path) if self.stderr_path else None,
        }


def build_command(
    args: argparse.Namespace,
    job: Job,
    *,
    questions_path: Path,
    haystack_path: Path,
) -> list[str]:
    assert job.output_dir is not None
    command = [
        str(args.python),
        str(args.wrapper),
        "--repo",
        str(args.repo),
        "--domain",
        job.domain,
        "--questions-path",
        str(questions_path),
        "--haystack-path",
        str(haystack_path),
        "--trajectories-path",
        str(args.trajectories),
        "--memory-config-path",
        str(job.config),
        "--output-dir",
        str(job.output_dir),
        "--model",
        args.model,
        "--base-url",
        args.base_url,
        "--api-key-env",
        args.api_key_env,
        "--max-completion-tokens",
        str(args.max_completion_tokens),
        "--memory-context-max-tokens",
        str(args.memory_context_max_tokens),
        "--prompt-build-max-workers",
        str(args.prompt_build_max_workers),
        "--reader-max-concurrent-requests",
        str(args.reader_max_concurrent_requests),
        "--timeout-seconds",
        str(args.timeout_seconds),
        "--evaluator-model",
        args.model,
        "--evaluator-base-url",
        args.base_url,
        "--evaluator-api-key-env",
        args.api_key_env,
        "--evaluator-reasoning-effort",
        "low",
        "--evaluator-max-completion-tokens",
        "2048",
        "--evaluator-timeout-seconds",
        str(args.timeout_seconds),
        "--temperature",
        "0",
        "--top-p",
        "0.95",
        "--top-k",
        "20",
    ]
    if not args.no_reader_thinking:
        command.append("--reader-enable-thinking")
    load_dir: Path | None = None
    if job.label == args.memory_cache_label:
        if args.memory_cache_prefix:
            load_dir = resolve_memory_cache_state(
                args.output_root,
                args.memory_cache_prefix,
                job.label,
                job.domain,
            )
        elif job.memory_cache_load_dir is not None:
            load_dir = job.memory_cache_load_dir
    if load_dir is not None:
        if not load_dir.is_dir():
            raise SystemExit(
                f"memory cache does not exist for {job.label}/{job.domain}: {load_dir}"
            )
        command.extend(("--load-memory-dir", str(load_dir)))
    if job.label == args.memory_cache_label and load_dir is None:
        command.append("--save-memory")
    if args.skip_evaluation and job.label == args.memory_cache_label:
        command.append("--skip-evaluation")
    return command


def promote_memory_cache(job: Job, *, cache_root: Path) -> None:
    """Publish one completed memory build as the stable automatic cache."""

    if (
        job.memory_cache_dir is None
        or job.output_dir is None
        or not memory_state_ready(job.output_dir)
        or memory_state_ready(job.memory_cache_dir)
    ):
        return
    cache_root.mkdir(parents=True, exist_ok=True)
    temporary = job.memory_cache_dir.with_name(
        f"{job.memory_cache_dir.name}.tmp-{uuid.uuid4().hex}"
    )
    temporary.mkdir(parents=True)
    shutil.copytree(
        job.output_dir / "memory_state",
        temporary / "memory_state",
    )
    atomic_write_json(
        temporary / "cache_manifest.json",
        {
            "created_at_utc": utc_now(),
            "source_run": job.output_dir.name,
            "label": job.label,
            "domain": job.domain,
            "config": str(job.config),
        },
    )
    if job.memory_cache_dir.exists():
        shutil.rmtree(temporary)
        job.memory_cache_load_dir = job.memory_cache_dir / "memory_state"
        return
    temporary.replace(job.memory_cache_dir)
    job.memory_cache_load_dir = job.memory_cache_dir / "memory_state"


def start_job(
    args: argparse.Namespace,
    job: Job,
    *,
    questions_path: Path,
    haystack_path: Path,
) -> None:
    job.output_dir = args.output_root / f"{args.run_prefix}-{job.run_label}"
    job.output_dir.mkdir(parents=True, exist_ok=False)
    job.stdout_path = job.output_dir / "stdout.log"
    job.stderr_path = job.output_dir / "stderr.log"
    job.stdout_handle = job.stdout_path.open("wb")
    job.stderr_handle = job.stderr_path.open("wb")
    command = build_command(
        args,
        job,
        questions_path=questions_path,
        haystack_path=haystack_path,
    )
    (job.output_dir / "command.json").write_text(
        json.dumps(command, indent=2) + "\n",
        encoding="utf-8",
    )
    environment = os.environ.copy()
    environment["OPENCODE_SESSION_ID"] = f"{args.run_prefix}-{uuid.uuid4().hex}"
    job.status = "running"
    job.started_at = utc_now()
    job.process = subprocess.Popen(
        command,
        cwd=Path(__file__).resolve().parents[1],
        env=environment,
        stdout=job.stdout_handle,
        stderr=job.stderr_handle,
    )
    job.pid = job.process.pid


def close_logs(job: Job) -> None:
    if job.stdout_handle is not None:
        job.stdout_handle.close()
        job.stdout_handle = None
    if job.stderr_handle is not None:
        job.stderr_handle.close()
        job.stderr_handle = None


def is_transport_failure(job: Job) -> bool:
    if not job.stderr_path or not job.stderr_path.is_file():
        return False
    text = job.stderr_path.read_text(encoding="utf-8", errors="replace")
    return bool(TRANSPORT_FAILURE.search(text))


def main() -> None:
    args = parse_args()
    if args.max_parallel < 1:
        raise SystemExit("--max-parallel must be positive")
    repo_hint = Path(__file__).resolve().parents[1]
    env_file = (
        args.env_file.expanduser().resolve()
        if args.env_file is not None
        else repo_hint / ".env.local"
    )
    load_env_file(env_file)
    if not os.environ.get(args.api_key_env):
        raise SystemExit(f"{args.api_key_env} is not set")

    repo = args.repo.expanduser().resolve()
    runtime_root = args.runtime_root.expanduser().resolve()
    output_root = args.output_root.expanduser().resolve()
    trajectories = args.trajectories.expanduser().resolve()
    code_root = Path(__file__).resolve().parents[1]
    args.repo = repo
    args.runtime_root = runtime_root
    args.output_root = output_root
    args.trajectories = trajectories
    memory_cache_root = (
        args.memory_cache_root.expanduser().resolve()
        if args.memory_cache_root is not None
        else output_root / ".memory-cache"
    )
    scratch_root = (
        args.scratch_root.expanduser().resolve()
        if args.scratch_root is not None
        else output_root / ".scratch" / args.run_prefix
    )
    temp_paths = configure_temp_environment(scratch_root)
    configs = parse_configs(args.config)
    domains = args.domain or sorted(
        path.name for path in runtime_root.iterdir() if path.is_dir()
    )
    output_root.mkdir(parents=True, exist_ok=True)

    jobs: list[Job] = []
    for domain in domains:
        questions_path = runtime_root / domain / "questions.jsonl"
        haystack_path = runtime_root / domain / "haystack.json"
        if not questions_path.is_file() or not haystack_path.is_file():
            raise SystemExit(f"missing runtime inputs for domain {domain}")
        for label, config in configs:
            job = Job(label=label, domain=domain, config=config)
            if label == args.memory_cache_label:
                if args.memory_cache_prefix:
                    explicit_state = resolve_memory_cache_state(
                        output_root,
                        args.memory_cache_prefix,
                        label,
                        domain,
                    )
                    if not memory_state_ready(explicit_state.parent):
                        raise SystemExit(
                            "memory cache does not exist for "
                            f"{label}/{domain}: {explicit_state}"
                        )
                    job.memory_cache_load_dir = explicit_state
                else:
                    cache_key = memory_cache_key(
                        repo=code_root,
                        label=label,
                        domain=domain,
                        config=config,
                        questions_path=questions_path,
                        haystack_path=haystack_path,
                        trajectories=trajectories,
                        model=args.model,
                    )
                    job.memory_cache_dir = (
                        memory_cache_root
                        / f"{label}-{domain}-{cache_key[:20]}"
                    )
                    if memory_state_ready(job.memory_cache_dir):
                        job.memory_cache_load_dir = (
                            job.memory_cache_dir / "memory_state"
                        )
            jobs.append(job)

    state_path = output_root / f"{args.run_prefix}-orchestrator.json"
    started_at = utc_now()

    def save_state() -> None:
        free_gib = free_memory_gib()
        disk = shutil.disk_usage(output_root)
        atomic_write_json(
            state_path,
            {
                "run_prefix": args.run_prefix,
                "started_at_utc": started_at,
                "updated_at_utc": utc_now(),
                "repo": str(repo),
                "runtime_root": str(runtime_root),
                "trajectories": str(trajectories),
                "output_root": str(output_root),
                "memory_cache_root": str(memory_cache_root),
                "scratch_root": str(scratch_root),
                "temp_paths": {
                    name: str(path) for name, path in temp_paths.items()
                },
                "model": args.model,
                "base_url": args.base_url,
                "max_parallel": args.max_parallel,
                "reader_max_concurrent_requests": (
                    args.reader_max_concurrent_requests
                ),
                "free_memory_gib": round(free_gib, 3),
                "free_disk_gib": round(disk.free / (1024**3), 3),
                "jobs": [job.state() for job in jobs],
            },
        )

    pending = list(jobs)
    running: list[Job] = []
    save_state()

    try:
        while pending or running:
            for job in list(running):
                assert job.process is not None
                returncode = job.process.poll()
                if returncode is None:
                    continue
                close_logs(job)
                running.remove(job)
                job.returncode = returncode
                job.finished_at = utc_now()
                job.process = None
                if returncode == 0:
                    promote_memory_cache(
                        job,
                        cache_root=memory_cache_root,
                    )
                aggregate = (
                    job.output_dir / "aggregated_metrics.json"
                    if job.output_dir
                    else None
                )
                memory_build_complete = (
                    args.skip_evaluation
                    and job.output_dir is not None
                    and job.label == args.memory_cache_label
                    and memory_state_ready(job.output_dir)
                )
                if returncode == 0 and (
                    (aggregate is not None and aggregate.is_file())
                    or memory_build_complete
                ):
                    job.status = "complete"
                elif (
                    job.attempt < args.max_transport_retries
                    and is_transport_failure(job)
                ):
                    job.status = "retried"
                    job.failure_kind = "transport"
                    retry = Job(
                        label=job.label,
                        domain=job.domain,
                        config=job.config,
                        attempt=job.attempt + 1,
                    )
                    jobs.append(retry)
                    pending.insert(0, retry)
                else:
                    job.status = "failed"
                    job.failure_kind = (
                        "transport" if is_transport_failure(job) else "benchmark"
                    )
                save_state()

            launched = False
            while pending and len(running) < args.max_parallel:
                if free_memory_gib() < args.minimum_free_gib:
                    break
                next_job = pending[0]
                cache_build = (
                    next_job.label == args.memory_cache_label
                    and next_job.memory_cache_load_dir is None
                )
                another_cache_build = any(
                    job.label == args.memory_cache_label
                    and job.memory_cache_load_dir is None
                    for job in running
                )
                if cache_build and another_cache_build:
                    break
                job = pending.pop(0)
                questions_path = runtime_root / job.domain / "questions.jsonl"
                haystack_path = runtime_root / job.domain / "haystack.json"
                start_job(
                    args,
                    job,
                    questions_path=questions_path,
                    haystack_path=haystack_path,
                )
                running.append(job)
                launched = True
                save_state()

            if not launched:
                time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        for job in running:
            if job.process is not None and job.process.poll() is None:
                job.process.terminate()
        for job in running:
            if job.process is not None:
                try:
                    job.process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    job.process.kill()
            close_logs(job)
            job.status = "interrupted"
            job.finished_at = utc_now()
        save_state()
        raise

    failures = [
        job for job in jobs if job.status not in {"complete", "retried"}
    ]
    save_state()
    print(
        json.dumps(
            {
                "state": str(state_path),
                "complete": len(jobs) - len(failures),
                "failed_or_retried": len(failures),
                "failed_jobs": [job.state() for job in failures],
            },
            ensure_ascii=False,
        )
    )
    if failures:
        raise SystemExit("one or more benchmark jobs did not complete")


if __name__ == "__main__":
    main()

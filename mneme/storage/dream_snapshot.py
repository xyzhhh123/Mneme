"""Crash-safe snapshots for a Dreaming scope transaction."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path

from ..domain import InvalidRecordError
from .workspace import ScopeWorkspace

_MANAGED_DIRECTORIES = (
    "notes",
    "topics",
    "wiki",
    "playbooks",
    "inbox",
    "archive",
)
_TRANSACTION_NAME = "dream-transaction.json"
_SNAPSHOT_READY = "SNAPSHOT_READY"


def transaction_marker_path(workspace: ScopeWorkspace) -> Path:
    return workspace.meta_dir / _TRANSACTION_NAME


def capture_scope_snapshot(workspace: ScopeWorkspace, target: Path) -> None:
    """Capture every mutable memory representation before a patch starts."""

    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    files = target / "files"
    files.mkdir()
    for name in _MANAGED_DIRECTORIES:
        source = workspace.root / name
        if source.exists():
            shutil.copytree(source, files / name)
    memory_index = workspace.memory_index_path
    if memory_index.exists():
        shutil.copy2(memory_index, target / "MEMORY.md")
    revisions = workspace.revisions_dir
    if revisions.exists():
        shutil.copytree(revisions, target / "revisions")

    source_db = sqlite3.connect(workspace.db_path)
    target_db = sqlite3.connect(target / "memory.sqlite")
    try:
        source_db.backup(target_db)
    finally:
        target_db.close()
        source_db.close()
    (target / _SNAPSHOT_READY).write_text("ready\n", encoding="ascii")


def restore_scope_snapshot(workspace: ScopeWorkspace, snapshot: Path) -> None:
    """Restore a completed scope snapshot in place."""

    if not (snapshot / _SNAPSHOT_READY).is_file():
        raise InvalidRecordError("Dreaming snapshot is incomplete")
    files = snapshot / "files"
    if not files.is_dir() or not (snapshot / "memory.sqlite").is_file():
        raise InvalidRecordError("Dreaming snapshot is incomplete")

    for name in _MANAGED_DIRECTORIES:
        current = workspace.ensure_safe_path(workspace.root / name)
        saved = files / name
        if current.exists():
            shutil.rmtree(current)
        if saved.exists():
            shutil.copytree(saved, current)
        else:
            current.mkdir(parents=True)

    memory_index = workspace.memory_index_path
    saved_index = snapshot / "MEMORY.md"
    if saved_index.exists():
        shutil.copy2(saved_index, memory_index)
    else:
        memory_index.unlink(missing_ok=True)

    revisions = workspace.revisions_dir
    saved_revisions = snapshot / "revisions"
    if revisions.exists():
        shutil.rmtree(revisions)
    if saved_revisions.exists():
        shutil.copytree(saved_revisions, revisions)
    else:
        revisions.mkdir(parents=True)

    shutil.copy2(snapshot / "memory.sqlite", workspace.db_path)
    for suffix in ("-wal", "-shm"):
        Path(str(workspace.db_path) + suffix).unlink(missing_ok=True)


def begin_dream_transaction(
    workspace: ScopeWorkspace,
    *,
    job_id: str,
    snapshot: Path,
) -> None:
    """Record the snapshot that must be restored if the process stops."""

    relative = snapshot.resolve().relative_to(workspace.root).as_posix()
    _write_json_atomic(
        transaction_marker_path(workspace),
        {
            "job_id": job_id,
            "snapshot": relative,
        },
    )


def finish_dream_transaction(workspace: ScopeWorkspace) -> None:
    transaction_marker_path(workspace).unlink(missing_ok=True)


def discard_scope_snapshot(snapshot: Path) -> None:
    """Best-effort cleanup after the snapshot is no longer needed."""

    if snapshot.exists():
        shutil.rmtree(snapshot, ignore_errors=True)


def recover_scope_transaction(lock_path: Path) -> bool:
    """Recover one interrupted scope transaction while its lock is held."""

    if lock_path.name != "scope.lock" or lock_path.parent.name != ".meta":
        return False
    workspace = ScopeWorkspace(lock_path.parent.parent)
    marker = transaction_marker_path(workspace)
    if not marker.exists():
        return False

    payload = json.loads(marker.read_text(encoding="utf-8"))
    job_id = payload.get("job_id")
    snapshot_value = payload.get("snapshot")
    if (
        not isinstance(job_id, str)
        or not job_id
        or not isinstance(snapshot_value, str)
        or not snapshot_value
    ):
        raise InvalidRecordError("Dreaming transaction marker is invalid")

    receipt = workspace.dream_jobs_dir / f"{job_id}.json"
    receipt_status = ""
    if receipt.is_file():
        receipt_payload = json.loads(receipt.read_text(encoding="utf-8"))
        status = receipt_payload.get("status")
        receipt_status = status if isinstance(status, str) else ""

    snapshot = workspace.ensure_safe_path(workspace.root / snapshot_value)
    if receipt_status != "applied":
        restore_scope_snapshot(workspace, snapshot)
        if receipt.is_file():
            receipt_payload["status"] = "recovered"
            _write_json_atomic(receipt, receipt_payload)

    marker.unlink()
    discard_scope_snapshot(snapshot)
    return True


def _write_json_atomic(path: Path, payload: object) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(temp, path)

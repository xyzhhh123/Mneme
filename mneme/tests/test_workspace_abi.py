from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mneme import (
    MemoryIndex,
    MemoryScope,
    MemoryState,
    MemoryStore,
    MemoryWorkspaceABI,
    RecordNotFound,
    ScopeWorkspace,
)

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=1)


def runtime(tmp_path: Path, clock=None):
    workspace = ScopeWorkspace(tmp_path / "scope")
    store = MemoryStore(workspace, MemoryScope.PROJECT, "project")
    index = MemoryIndex(workspace)
    return store, index, MemoryWorkspaceABI(store, index, clock=clock)


def test_workspace_abi_reads_writes_and_lists_notes(tmp_path: Path) -> None:
    store, index, abi = runtime(tmp_path)

    revision = abi.write("topics/project.md", "# Project\n\nUse pnpm.")
    assert revision == 1
    assert abi.read("topics/project.md") == "# Project\n\nUse pnpm."
    assert any(
        entry.path == "topics/project.md" for entry in abi.list("topics")
    )
    assert store.list_records()[0].path == "topics/project.md"


def test_model_owned_memory_index_survives_rebuild(tmp_path: Path) -> None:
    store, index, abi = runtime(tmp_path)
    store.create_note("notes/one.md", "# One", note_id="one")
    index.rebuild(store)

    abi.write("MEMORY.md", "# My Memory\n\n- one")
    index.rebuild(store)

    assert abi.read("MEMORY.md") == "# My Memory\n\n- one"


def test_workspace_path_read_and_list_hide_expired_records(
    tmp_path: Path,
) -> None:
    current = [NOW]
    store, index, abi = runtime(tmp_path, clock=lambda: current[0])
    store.create_note(
        "notes/expired.md",
        "# Expired\n\nsecret expired body",
        note_id="expired",
        valid_until=LATER,
        now=NOW,
    )
    index.rebuild(store)

    assert abi.read("notes/expired.md").endswith("secret expired body")
    assert [entry.path for entry in abi.list("notes")] == ["notes/expired.md"]

    current[0] = LATER + timedelta(seconds=1)

    with pytest.raises(RecordNotFound):
        abi.read("notes/expired.md")
    assert abi.list("notes") == ()


def test_workspace_path_read_and_list_hide_stale_records(
    tmp_path: Path,
) -> None:
    store, index, abi = runtime(tmp_path)
    evidence = store.append_evidence(
        "workspace-stale",
        "Stale lifecycle evidence",
        now=NOW,
    )
    store.create_note(
        "notes/stale.md",
        "# Stale\n\nsecret stale body",
        note_id="stale",
        evidence_refs=(evidence,),
        now=NOW,
    )
    index.rebuild(store)
    store.transition_state(
        "stale",
        MemoryState.STALE,
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="stale for ABI test",
        now=LATER,
    )

    with pytest.raises(RecordNotFound):
        abi.read("notes/stale.md")
    assert abi.list("notes") == ()

from datetime import datetime, timedelta, timezone
from pathlib import Path

from mneme.bootstrap import BootstrapBudgetPolicy, BootstrapBuilder
from mneme.domain import MemoryScope, MemoryState
from mneme.index import MemoryIndex
from mneme.storage import MemoryStore, ScopeWorkspace

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=1)


def make_store(home: Path) -> MemoryStore:
    return MemoryStore(
        ScopeWorkspace(home / "project-one"),
        MemoryScope.PROJECT,
        "project-one",
    )


def evidence_for(store: MemoryStore, name: str):
    return store.append_evidence(
        f"evidence-{name}",
        f"Lifecycle evidence for {name}",
        kind="memory_lifecycle",
        now=NOW,
    )


def test_rebuild_indexes_leaf_sections_with_source_lines(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_note(
        "notes/guide.md",
        "# Guide\n\nintro\n\n## Setup\n\nsetup body\n\n## Verify\n\nverify body\n",
        note_id="guide",
        now=NOW,
    )
    index = MemoryIndex(store.workspace)

    stats = index.rebuild(store)
    units = index.units("guide")

    assert stats.notes == 1
    assert stats.units == 3
    assert [unit.heading_path for unit in units] == [
        ("Guide",),
        ("Guide", "Setup"),
        ("Guide", "Verify"),
    ]
    assert [(unit.line_start, unit.line_end) for unit in units] == [
        (1, 3),
        (5, 7),
        (9, 11),
    ]
    memory_index = store.workspace.memory_index_path.read_text(encoding="utf-8")
    assert "## `notes/guide.md`" in memory_index
    assert "Guide > Setup (lines 5-7)" in memory_index


def test_workspace_representation_directories_are_created(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    for path in (
        store.workspace.topics_dir,
        store.workspace.wiki_dir,
        store.workspace.playbooks_dir,
        store.workspace.inbox_dir,
    ):
        assert path.is_dir()


def test_markdown_links_create_backlinks(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_note(
        "notes/a.md",
        "# A\n\nSee [B](b.md).",
        note_id="a",
        now=NOW,
    )
    store.create_note(
        "notes/b.md",
        "# B\n\nbody",
        note_id="b",
        now=NOW,
    )
    index = MemoryIndex(store.workspace)
    index.rebuild(store)

    assert index.outgoing_links("a") == (("notes/b.md", "B"),)
    assert index.backlinks("b") == (("a", "B"),)


def test_bootstrap_budget_scales_with_context_and_clamps() -> None:
    policy = BootstrapBudgetPolicy(ratio=0.01, minimum=500, maximum=2_000)

    assert policy.for_context(10_000) == 500
    assert policy.for_context(100_000) == 1_000
    assert policy.for_context(500_000) == 2_000


def test_rebuild_excludes_stale_and_deleted_records(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    evidence = evidence_for(store, "one")
    store.create_note(
        "notes/one.md",
        "# One\n\nbody\n",
        note_id="one",
        evidence_refs=(evidence,),
        now=NOW,
    )
    store.create_note("notes/two.md", "# Two\n\nbody\n", note_id="two", now=NOW)
    store.transition_state(
        "one",
        MemoryState.STALE,
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="stale",
        now=LATER,
    )
    index = MemoryIndex(store.workspace)

    stats = index.rebuild(store)

    assert stats.notes == 1
    assert {unit.note_id for unit in index.units()} == {"two"}


def test_rebuild_note_removes_old_structural_units(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\n## Old\n\nold\n",
        note_id="one",
        now=NOW,
    )
    index = MemoryIndex(store.workspace)
    index.rebuild(store)
    assert [unit.heading_path[-1] for unit in index.units("one")] == ["Old"]

    store.update_note(
        "one",
        "# One\n\n## New\n\nnew\n",
        expected_revision=1,
        now=LATER,
    )
    count = index.rebuild_note(store, "one")

    assert count == 1
    assert [unit.heading_path[-1] for unit in index.units("one")] == ["New"]


def test_unheaded_note_uses_markdown_blocks(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    store.create_note(
        "notes/plain.md",
        "first paragraph\n\nsecond paragraph\n",
        note_id="plain",
        now=NOW,
    )
    index = MemoryIndex(store.workspace)
    index.rebuild(store)

    units = index.units("plain")
    assert [unit.kind for unit in units] == ["paragraph", "paragraph"]
    assert all(unit.heading_path == () for unit in units)


def test_bootstrap_is_deterministic_and_uses_active_records(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    evidence = evidence_for(store, "one")
    first = store.create_note(
        "notes/one.md",
        "# One\n\nbody\n",
        note_id="one",
        evidence_refs=(evidence,),
        now=NOW,
    )
    store.create_note(
        "notes/two.md",
        "# Two\n\nbody\n",
        note_id="two",
        now=LATER,
    )
    index = MemoryIndex(store.workspace)
    index.rebuild(store)
    builder = BootstrapBuilder(store, index)

    initial = builder.build(token_budget=400)
    repeated = builder.build(token_budget=400)
    assert initial == repeated
    assert "notes/one.md: One" in initial.text
    assert "notes/two.md: Two" in initial.text

    store.transition_state(
        first.id,
        MemoryState.ARCHIVED,
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="archive",
        now=LATER + timedelta(minutes=1),
    )
    index.rebuild_note(store, first.id)
    refreshed = builder.build(token_budget=400)

    assert "notes/one.md" not in refreshed.text
    assert "notes/two.md: Two" in refreshed.text
    assert refreshed.memory_generation > initial.memory_generation


def test_create_index_bootstrap_delete_vertical_slice(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    evidence = evidence_for(store, "one")
    store.create_note(
        "notes/one.md",
        "# One\n\nbody\n",
        note_id="one",
        evidence_refs=(evidence,),
        now=NOW,
    )
    index = MemoryIndex(store.workspace)
    index.rebuild(store)
    builder = BootstrapBuilder(store, index)
    assert "notes/one.md: One" in builder.build(token_budget=400).text

    store.delete_note(
        "one",
        expected_revision=1,
        expected_generation=store.generation().generation,
        actor="test",
        reason="obsolete",
        now=LATER,
    )
    index.rebuild_note(store, "one")
    after_delete = builder.build(token_budget=400)

    assert "notes/one.md" not in after_delete.text
    assert index.units("one") == ()

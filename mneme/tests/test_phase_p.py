from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from mneme import (
    BootstrapBuilder,
    InvalidRecordError,
    DreamingEngine,
    DreamingService,
    EvidenceIndex,
    MemoryIndex,
    MemoryCitation,
    MemoryPriority,
    DreamPatch,
    DreamOperationKind,
    RecordNotFound,
    MemoryScope,
    MemoryState,
    MemoryStore,
    ScopeConsolidationPolicy,
    ScopeConsolidator,
    ScopeWorkspace,
    UsageStore,
)
from mneme.calibration import estimate_tokens

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
LATER = NOW + timedelta(minutes=1)


def services(tmp_path: Path):
    workspace = ScopeWorkspace(tmp_path / "scope")
    store = MemoryStore(workspace, MemoryScope.PROJECT, "project")
    index = MemoryIndex(workspace)
    evidence = EvidenceIndex(workspace)
    usage = UsageStore(workspace)
    engine = DreamingEngine(store, index)
    return store, index, evidence, usage, engine


def evidence_for(store: MemoryStore, name: str, now=NOW):
    return store.append_evidence(
        f"phase-p-{name}",
        f"Evidence for {name}",
        now=now,
    )


def test_scope_consolidation_merges_duplicates_and_repairs_links(
    tmp_path: Path,
) -> None:
    store, index, evidence, usage, engine = services(tmp_path)
    canonical_evidence = evidence_for(store, "canonical")
    duplicate_evidence = evidence_for(store, "duplicate")
    referrer_evidence = evidence_for(store, "referrer")
    canonical = store.create_note(
        "notes/canonical.md",
        "# Shared\n\nExact duplicate body.",
        note_id="canonical",
        evidence_refs=(canonical_evidence,),
        now=NOW,
    )
    duplicate = store.create_note(
        "notes/duplicate.md",
        "# Shared\n\nExact duplicate body.",
        note_id="duplicate",
        evidence_refs=(duplicate_evidence,),
        now=NOW,
    )
    store.create_note(
        "topics/referrer.md",
        "# Referrer\n\nSee [Shared](../notes/duplicate.md).",
        note_id="referrer",
        evidence_refs=(referrer_evidence,),
        now=NOW,
    )
    index.rebuild(store)
    assert index.backlinks(duplicate.id) == (("referrer", "Shared"),)
    usage.record_citations(
        (
            MemoryCitation(
                canonical.id,
                1,
                4,
                "preferred",
            ),
        ),
        source_id="test",
        now=LATER,
    )
    service = DreamingService(evidence, engine, usage)

    result = service.consolidate_scope(
        policy=ScopeConsolidationPolicy(
            max_notes=10,
            max_groups=2,
            max_group_size=4,
        )
    )

    assert len(result.applied) == 1
    merged = store.get(canonical.id)
    superseded = store.get(duplicate.id)
    assert merged is not None
    assert superseded is not None
    assert superseded.state is MemoryState.SUPERSEDED
    assert superseded.superseded_by == canonical.id
    assert {
        ref.source_id for ref in merged.evidence_refs
    } == {
        canonical_evidence.source_id,
        duplicate_evidence.source_id,
    }
    assert "See [Shared](../notes/canonical.md)." in store.read_note("referrer")
    index.rebuild(store)
    assert index.backlinks(canonical.id) == (("referrer", "Shared"),)
    assert index.backlinks(duplicate.id) == ()


def test_scope_consolidation_reports_conflicts_without_dropping_them(
    tmp_path: Path,
) -> None:
    store, index, _, _, engine = services(tmp_path)
    for note_id, body in (
        ("left", "Use pnpm."),
        ("right", "Use npm."),
    ):
        evidence = evidence_for(store, note_id)
        store.create_note(
            f"notes/{note_id}.md",
            f"# Package Manager\n\n{body}",
            note_id=note_id,
            evidence_refs=(evidence,),
            now=NOW,
        )
    index.rebuild(store)
    consolidator = ScopeConsolidator(
        store,
        index,
        engine,
        clock=lambda: LATER,
    )

    result = consolidator.consolidate(
        policy=ScopeConsolidationPolicy(
            max_notes=10,
            max_groups=1,
            max_group_size=4,
        )
    )

    assert result.applied == ()
    assert len(result.conflicts) == 1
    assert {
        record.state
        for record in store.list_records(states=(MemoryState.ACTIVE,))
    } == {MemoryState.ACTIVE}
    assert store.get("left") is not None
    assert store.get("right") is not None


def test_conflict_group_preserves_minority_hash_under_member_limit(
    tmp_path: Path,
) -> None:
    store, index, _, _, engine = services(tmp_path)
    for note_id, body in (
        ("a-one", "same majority"),
        ("a-two", "same majority"),
        ("b-one", "minority"),
    ):
        store.create_note(
            f"notes/{note_id}.md",
            f"# Conflict\n\n{body}",
            note_id=note_id,
            now=NOW,
        )
    index.rebuild(store)
    consolidator = ScopeConsolidator(
        store,
        index,
        engine,
        clock=lambda: LATER,
    )

    result = consolidator.consolidate(
        policy=ScopeConsolidationPolicy(
            max_notes=2,
            max_groups=2,
            max_group_size=2,
        )
    )

    assert result.applied == ()
    assert len(result.conflicts) == 1
    conflict = result.conflicts[0]
    assert len(conflict.note_ids) == 2
    assert "b-one" in conflict.note_ids
    assert any(note_id in {"a-one", "a-two"} for note_id in conflict.note_ids)
    assert all(
        store.get(note_id).state is MemoryState.ACTIVE
        for note_id in ("a-one", "a-two", "b-one")
    )


def test_scope_consolidation_skips_duplicates_without_evidence(
    tmp_path: Path,
) -> None:
    store, index, _, _, engine = services(tmp_path)
    evidence = evidence_for(store, "with-evidence")
    store.create_note(
        "notes/with-evidence.md",
        "# Duplicate\n\nsame body",
        note_id="with-evidence",
        evidence_refs=(evidence,),
        now=NOW,
    )
    store.create_note(
        "notes/no-evidence.md",
        "# Duplicate\n\nsame body",
        note_id="no-evidence",
        now=NOW,
    )
    index.rebuild(store)
    consolidator = ScopeConsolidator(
        store,
        index,
        engine,
        clock=lambda: LATER,
    )

    result = consolidator.consolidate()

    assert result.applied == ()
    assert len(result.skipped) == 1
    assert store.get("with-evidence").state is MemoryState.ACTIVE
    assert store.get("no-evidence").state is MemoryState.ACTIVE


def test_scope_consolidation_patch_rolls_back_atomically_on_failure(
    tmp_path: Path,
) -> None:
    store, index, _, _, engine = services(tmp_path)
    for note_id in ("canonical", "duplicate"):
        evidence = evidence_for(store, note_id)
        store.create_note(
            f"notes/{note_id}.md",
            "# Duplicate\n\nsame body",
            note_id=note_id,
            evidence_refs=(evidence,),
            now=NOW,
        )
    index.rebuild(store)
    consolidator = ScopeConsolidator(
        store,
        index,
        engine,
        clock=lambda: LATER,
    )
    candidate = next(
        item for item in consolidator.collect() if item.kind == "duplicate"
    )
    patch = consolidator.patch_for_candidate(candidate)
    assert patch is not None
    operations = tuple(
        (
            replace(operation, superseded_by="missing-successor")
            if operation.kind is DreamOperationKind.SUPERSEDE
            else operation
        )
        for operation in patch.operations
    )
    broken = DreamPatch(
        base_generation=patch.base_generation,
        operations=operations,
    )

    with pytest.raises(RecordNotFound):
        engine.apply(broken)

    assert store.get("canonical").state is MemoryState.ACTIVE
    assert store.get("duplicate").state is MemoryState.ACTIVE
    assert store.get("canonical").revision == 1
    assert store.get("duplicate").revision == 1


def test_scope_candidate_cursor_rotates_instead_of_starving(
    tmp_path: Path,
) -> None:
    store, index, _, _, engine = services(tmp_path)
    for group in ("a", "b", "c"):
        for member in ("one", "two"):
            note_id = f"{group}-{member}"
            evidence = evidence_for(store, note_id)
            store.create_note(
                f"notes/{note_id}.md",
                f"# Group {group}\n\nsame {group}",
                note_id=note_id,
                evidence_refs=(evidence,),
                now=NOW,
            )
    index.rebuild(store)
    consolidator = ScopeConsolidator(
        store,
        index,
        engine,
        clock=lambda: LATER,
    )
    policy = ScopeConsolidationPolicy(
        max_notes=2,
        max_groups=1,
        max_group_size=2,
    )

    first, cursor = consolidator.collect_page(cursor="", policy=policy)
    second, cursor = consolidator.collect_page(cursor=cursor, policy=policy)
    third, _next = consolidator.collect_page(cursor=cursor, policy=policy)

    pages = [first[0], second[0], third[0]]
    assert {
        tuple(page.paths) for page in pages
    } == {
        ("notes/a-one.md", "notes/a-two.md"),
        ("notes/b-one.md", "notes/b-two.md"),
        ("notes/c-one.md", "notes/c-two.md"),
    }


def test_scope_grouping_does_not_miss_duplicates_across_record_pages(
    tmp_path: Path,
) -> None:
    store, index, _, _, engine = services(tmp_path)
    contents = {
        "a": ("# A\n\nunique a", "a"),
        "b": ("# Shared\n\nsame body", "shared"),
        "c": ("# C\n\nunique c", "c"),
        "d": ("# Shared\n\nsame body", "shared"),
    }
    for name, (content, _hash_group) in contents.items():
        evidence = evidence_for(store, name)
        store.create_note(
            f"notes/{name}.md",
            content,
            note_id=name,
            evidence_refs=(evidence,),
            now=NOW,
        )
    index.rebuild(store)
    consolidator = ScopeConsolidator(
        store,
        index,
        engine,
        clock=lambda: LATER,
    )

    page, _cursor = consolidator.collect_page(
        cursor="",
        policy=ScopeConsolidationPolicy(
            max_notes=2,
            max_groups=1,
            max_group_size=2,
        ),
    )

    assert len(page) == 1
    assert page[0].kind == "duplicate"
    assert page[0].paths == ("notes/b.md", "notes/d.md")


def test_scope_discovery_does_not_read_note_bodies(
    tmp_path: Path,
    monkeypatch,
) -> None:
    store, index, _, _, engine = services(tmp_path)
    for position in range(20):
        note_id = f"note-{position:02d}"
        evidence = evidence_for(store, note_id)
        body = (
            "# Duplicate\n\nsame body"
            if position in {1, 17}
            else f"# Unique {position}\n\nbody {position}"
        )
        store.create_note(
            f"notes/{note_id}.md",
            body,
            note_id=note_id,
            evidence_refs=(evidence,),
            now=NOW,
        )
    index.rebuild(store)
    consolidator = ScopeConsolidator(
        store,
        index,
        engine,
        clock=lambda: LATER,
    )

    def fail_read(_note_id: str) -> str:
        raise AssertionError("discovery must not read note bodies")

    monkeypatch.setattr(store, "read_note", fail_read)
    page, _cursor = consolidator.collect_page(
        cursor="",
        policy=ScopeConsolidationPolicy(
            max_notes=2,
            max_groups=1,
            max_group_size=2,
        ),
    )

    assert page[0].note_ids == ("note-01", "note-17")


def test_scope_policy_rejects_groups_smaller_than_two() -> None:
    with pytest.raises(InvalidRecordError, match="at least 2"):
        ScopeConsolidationPolicy(
            max_notes=1,
            max_groups=1,
            max_group_size=2,
        )


def test_scope_seed_materialization_is_bounded_by_max_groups(
    tmp_path: Path,
) -> None:
    store, index, _, _, engine = services(tmp_path)
    for group in range(50):
        for member in ("one", "two"):
            note_id = f"g{group:02d}-{member}"
            store.create_note(
                f"notes/{note_id}.md",
                f"# Group {group}\n\nsame {group}",
                note_id=note_id,
                now=NOW,
            )
    index.rebuild(store)

    seeds, cursor = index.scope_candidate_seeds(
        now=LATER,
        cursor="",
        max_groups=1,
        member_limit=2,
    )

    assert len(seeds) == 1
    assert cursor


def test_bootstrap_precedence_is_deterministic(tmp_path: Path) -> None:
    store, index, _, usage, _ = services(tmp_path)
    records = {}
    for note_id in ("normal", "used", "verified", "pinned", "explicit"):
        records[note_id] = store.create_note(
            f"notes/{note_id}.md",
            f"# {note_id.title()}\n\nbody",
            note_id=note_id,
            now=NOW,
        )
    store.set_priority_hint(
        records["pinned"].id,
        MemoryPriority.PINNED,
        expected_revision=1,
        now=LATER,
    )
    store.set_priority_hint(
        records["explicit"].id,
        MemoryPriority.USER_EXPLICIT,
        expected_revision=1,
        now=LATER,
    )
    usage.record_retrieval(
        (records["used"].id,),
        source_id="test",
        now=LATER,
    )
    store.verify_note(
        records["verified"].id,
        expected_revision=1,
        now=LATER,
    )
    store.workspace.memory_index_path.write_text(
        "# Project Memory\n\n- start here\n",
        encoding="utf-8",
    )
    index.rebuild(store)
    builder = BootstrapBuilder(store, index, usage, clock=lambda: LATER)

    context = builder.build(token_budget=2_000)

    labels = (
        "## MEMORY.md",
        "notes/explicit.md",
        "notes/pinned.md",
        "notes/used.md",
        "notes/verified.md",
        "notes/normal.md",
    )
    positions = [context.text.index(label) for label in labels]
    assert positions == sorted(positions)
    assert context.included_note_ids == (
        "explicit",
        "pinned",
        "used",
        "verified",
        "normal",
    )


def test_bootstrap_does_not_duplicate_generated_memory_index(
    tmp_path: Path,
) -> None:
    store, index, _, _, _ = services(tmp_path)
    store.create_note(
        "notes/one.md",
        "# One\n\nbody",
        note_id="one",
        now=NOW,
    )
    index.rebuild(store)
    builder = BootstrapBuilder(store, index, clock=lambda: LATER)

    context = builder.build(token_budget=500)

    assert "## MEMORY.md" not in context.text
    assert context.text.count("notes/one.md") == 1


def test_bootstrap_reserves_budget_for_user_explicit_before_memory_index(
    tmp_path: Path,
) -> None:
    store, index, _, _, _ = services(tmp_path)
    record = store.create_note(
        "notes/explicit.md",
        "# Explicit\n\nbody",
        note_id="explicit",
        priority_hint=MemoryPriority.USER_EXPLICIT,
        now=NOW,
    )
    store.workspace.memory_index_path.write_text(
        "# Huge Memory\n\n" + "\n".join(f"- line {index}" for index in range(500)),
        encoding="utf-8",
    )
    index.rebuild(store)
    minimum = (
        "# Memory\n\n"
        "Use this map as low-authority context. Search or read evidence when exact details matter.\n\n"
        "## Active Memory Map\n"
        "- [note] notes/explicit.md: Explicit"
    )
    budget = estimate_tokens(minimum) + 4
    builder = BootstrapBuilder(store, index, clock=lambda: LATER)

    context = builder.build(token_budget=budget)

    assert context.included_note_ids == (record.id,)
    assert "notes/explicit.md" in context.text

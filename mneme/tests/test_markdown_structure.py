from mneme.calibration import (
    estimate_tokens,
    scan_markdown,
    summarize_lengths,
)


def test_leaf_sections_use_heading_structure() -> None:
    document = scan_markdown(
        "# Root\n\nintro\n\n"
        "## Child A\n\nA body\n\n"
        "## Child B\n\nB body\n"
    )

    leaves = [section for section in document.sections if section.is_leaf]
    assert [section.heading_path for section in leaves] == [
        ("Root", "Child A"),
        ("Root", "Child B"),
    ]
    assert leaves[0].line_start == 5
    assert leaves[0].line_end == 7
    assert "A body" in leaves[0].text


def test_code_fence_remains_one_block() -> None:
    document = scan_markdown(
        "## Code\n\n```python\nprint('one')\nprint('two')\n```\n"
    )

    code = [block for block in document.blocks if block.kind == "code"]
    assert len(code) == 1
    assert code[0].line_start == 3
    assert code[0].line_end == 6


def test_list_and_table_are_structural_blocks() -> None:
    document = scan_markdown(
        "- one\n- two\n\n"
        "| Name | Value |\n"
        "| --- | --- |\n"
        "| a | 1 |\n"
    )

    assert [block.kind for block in document.blocks] == ["list", "table"]


def test_unheaded_document_falls_back_to_blocks() -> None:
    document = scan_markdown("first paragraph\n\nsecond paragraph\n")

    assert document.sections == ()
    assert [unit.kind for unit in document.candidate_units] == [
        "paragraph",
        "paragraph",
    ]


def test_parent_local_content_is_not_lost_when_children_exist() -> None:
    document = scan_markdown(
        "# Root\n\nroot body\n\n## Child\n\nchild body\n"
    )

    assert [unit.heading_path for unit in document.candidate_units] == [
        ("Root",),
        ("Root", "Child"),
    ]
    assert "root body" in document.candidate_units[0].text


def test_token_estimate_and_summary_are_deterministic() -> None:
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("你好") == 2
    summary = summarize_lengths([1, 2, 3, 4])
    assert summary.count == 4
    assert summary.p50 == 2
    assert summary.p95 == 4

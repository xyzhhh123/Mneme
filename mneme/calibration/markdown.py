"""Structure-only Markdown scanner for chunking calibration."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from statistics import mean

_HEADING = re.compile(r"^(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_FENCE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
_LIST = re.compile(r"^[ \t]*(?:[-*+]|\d+\.)[ \t]+\S")
_BLOCKQUOTE = re.compile(r"^[ \t]*>[ \t]?")
_TABLE_SEPARATOR = re.compile(
    r"^[ \t]*\|?[ \t]*:?-{3,}:?[ \t]*(?:\|[ \t]*:?-{3,}:?[ \t]*)+\|?[ \t]*$"
)


@dataclass(frozen=True, slots=True)
class MarkdownBlock:
    """One structural Markdown block with a stable source range."""

    kind: str
    line_start: int
    line_end: int
    heading_path: tuple[str, ...]
    text: str

    @property
    def char_count(self) -> int:
        return len(self.text)

    @property
    def estimated_tokens(self) -> int:
        return estimate_tokens(self.text)


@dataclass(frozen=True, slots=True)
class HeadingSection:
    """One heading-owned section in the source document."""

    level: int
    heading_path: tuple[str, ...]
    line_start: int
    line_end: int
    text: str
    has_child: bool

    @property
    def is_leaf(self) -> bool:
        return not self.has_child

    @property
    def has_local_content(self) -> bool:
        lines = self.text.splitlines()
        return any(line.strip() for line in lines[1:])

    @property
    def char_count(self) -> int:
        return len(self.text)

    @property
    def estimated_tokens(self) -> int:
        return estimate_tokens(self.text)


@dataclass(frozen=True, slots=True)
class MarkdownDocument:
    """Parsed blocks and heading sections for one Markdown source."""

    blocks: tuple[MarkdownBlock, ...]
    sections: tuple[HeadingSection, ...]

    @property
    def candidate_units(self) -> tuple[MarkdownBlock | HeadingSection, ...]:
        """Return structural retrieval units without imposing a token threshold."""

        sections = tuple(
            section for section in self.sections if section.has_local_content
        )
        if sections:
            return sections
        return tuple(block for block in self.blocks if block.kind != "heading")


@dataclass(frozen=True, slots=True)
class TokenSummary:
    """Descriptive length statistics for one structural unit kind."""

    count: int
    mean: float
    p50: int
    p75: int
    p90: int
    p95: int
    p99: int
    maximum: int


def scan_markdown(text: str) -> MarkdownDocument:
    """Parse Markdown into blocks and heading sections without token splitting."""

    lines = text.splitlines()
    blocks: list[MarkdownBlock] = []
    heading_stack: list[tuple[int, str]] = []
    index = 0

    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue

        heading = _HEADING.match(line)
        if heading:
            level = len(heading.group(1))
            title = heading.group(2).strip()
            while heading_stack and heading_stack[-1][0] >= level:
                heading_stack.pop()
            heading_stack.append((level, title))
            blocks.append(
                MarkdownBlock(
                    kind="heading",
                    line_start=index + 1,
                    line_end=index + 1,
                    heading_path=tuple(item[1] for item in heading_stack),
                    text=line,
                )
            )
            index += 1
            continue

        fence = _FENCE.match(line)
        if fence:
            marker = fence.group(1)
            start = index
            index += 1
            while index < len(lines):
                if lines[index].lstrip().startswith(marker[0] * len(marker)):
                    index += 1
                    break
                index += 1
            blocks.append(
                _block(
                    "code",
                    lines,
                    start,
                    index,
                    tuple(item[1] for item in heading_stack),
                )
            )
            continue

        if _is_table_start(lines, index):
            start = index
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                index += 1
            blocks.append(
                _block(
                    "table",
                    lines,
                    start,
                    index,
                    tuple(item[1] for item in heading_stack),
                )
            )
            continue

        if _LIST.match(line):
            start = index
            index += 1
            while index < len(lines):
                candidate = lines[index]
                if not candidate.strip():
                    break
                if _LIST.match(candidate) or candidate[:1].isspace():
                    index += 1
                    continue
                break
            blocks.append(
                _block(
                    "list",
                    lines,
                    start,
                    index,
                    tuple(item[1] for item in heading_stack),
                )
            )
            continue

        if _BLOCKQUOTE.match(line):
            start = index
            index += 1
            while index < len(lines) and _BLOCKQUOTE.match(lines[index]):
                index += 1
            blocks.append(
                _block(
                    "blockquote",
                    lines,
                    start,
                    index,
                    tuple(item[1] for item in heading_stack),
                )
            )
            continue

        start = index
        index += 1
        while index < len(lines):
            candidate = lines[index]
            if not candidate.strip():
                break
            if (
                _HEADING.match(candidate)
                or _FENCE.match(candidate)
                or _LIST.match(candidate)
                or _BLOCKQUOTE.match(candidate)
                or _is_table_start(lines, index)
            ):
                break
            index += 1
        blocks.append(
            _block(
                "paragraph",
                lines,
                start,
                index,
                tuple(item[1] for item in heading_stack),
            )
        )

    return MarkdownDocument(
        blocks=tuple(blocks),
        sections=tuple(_heading_sections(lines)),
    )


def estimate_tokens(text: str) -> int:
    """Return a language-agnostic conservative token estimate."""

    if not text:
        return 0
    ascii_count = sum(1 for char in text if ord(char) < 128)
    non_ascii_count = len(text) - ascii_count
    return max(1, math.ceil(ascii_count / 4) + non_ascii_count)


def summarize_lengths(values: list[int]) -> TokenSummary:
    if not values:
        return TokenSummary(0, 0.0, 0, 0, 0, 0, 0, 0)
    ordered = sorted(values)
    return TokenSummary(
        count=len(ordered),
        mean=round(mean(ordered), 2),
        p50=_percentile(ordered, 0.50),
        p75=_percentile(ordered, 0.75),
        p90=_percentile(ordered, 0.90),
        p95=_percentile(ordered, 0.95),
        p99=_percentile(ordered, 0.99),
        maximum=ordered[-1],
    )


def _heading_sections(lines: list[str]) -> list[HeadingSection]:
    headings: list[tuple[int, int, str, tuple[str, ...]]] = []
    stack: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        match = _HEADING.match(line)
        if not match:
            continue
        level = len(match.group(1))
        title = match.group(2).strip()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        headings.append((index, level, title, tuple(item[1] for item in stack)))

    sections: list[HeadingSection] = []
    for position, (start, level, _title, heading_path) in enumerate(headings):
        boundary = len(lines)
        first_child: int | None = None
        has_child = False
        for next_start, next_level, _next_title, _next_path in headings[position + 1 :]:
            if next_level <= level:
                boundary = next_start
                break
            if next_level > level:
                has_child = True
                if first_child is None:
                    first_child = next_start
                continue
        local_end = first_child if first_child is not None else boundary
        content_end = local_end
        while content_end > start + 1 and not lines[content_end - 1].strip():
            content_end -= 1
        text = "\n".join(lines[start:content_end])
        sections.append(
            HeadingSection(
                level=level,
                heading_path=heading_path,
                line_start=start + 1,
                line_end=max(start + 1, content_end),
                text=text,
                has_child=has_child,
            )
        )
    return sections


def _block(
    kind: str,
    lines: list[str],
    start: int,
    end: int,
    heading_path: tuple[str, ...],
) -> MarkdownBlock:
    return MarkdownBlock(
        kind=kind,
        line_start=start + 1,
        line_end=max(start + 1, end),
        heading_path=heading_path,
        text="\n".join(lines[start:end]).rstrip(),
    )


def _is_table_start(lines: list[str], index: int) -> bool:
    if index + 1 >= len(lines) or "|" not in lines[index]:
        return False
    return _TABLE_SEPARATOR.fullmatch(lines[index + 1]) is not None


def _percentile(ordered: list[int], fraction: float) -> int:
    position = max(0, math.ceil(len(ordered) * fraction) - 1)
    return ordered[min(position, len(ordered) - 1)]

#!/usr/bin/env python3
"""Keep the seven Mneme READMEs structurally synchronized."""

from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = [
    "README.md",
    "docs/readme/en.md",
    "docs/readme/ja.md",
    "docs/readme/ko.md",
    "docs/readme/es.md",
    "docs/readme/fr.md",
    "docs/readme/de.md",
]

HEADING = re.compile(r"^(#{2,3})\s+(.*)$", re.MULTILINE)
ANCHOR_LINK = re.compile(r"\]\(#([^)]+)\)")
MD_LINK = re.compile(r"\]\((?!https?://|#|mailto:)([^)#]+\.md)(?:#[^)]*)?\)")
FENCE = re.compile(r"^```", re.MULTILINE)
TABLE_ROW = re.compile(r"^\|.*\|\s*$", re.MULTILINE)


def slug(heading: str) -> str:
    out: list[str] = []
    for char in heading.strip():
        if char in ("\ufe0f", "\ufe0e"):
            continue
        if char == " ":
            out.append(" ")
        elif char in "-_":
            out.append(char)
        elif unicodedata.category(char)[0] in ("L", "N"):
            out.append(char.lower())
    return "".join(out).replace(" ", "-")


def main() -> int:
    problems: list[str] = []
    texts: dict[str, str] = {}
    switchers: dict[str, str] = {}
    skeletons: dict[str, list[int]] = {}
    shapes: dict[str, tuple[int, int, int]] = {}

    for name in FILES:
        path = ROOT / name
        if not path.exists():
            problems.append(f"{name}: missing")
            continue
        text = path.read_text(encoding="utf-8")
        texts[name] = text

        for line in text.splitlines():
            if line.startswith("[English]("):
                switchers[name] = line.strip()
                break
        else:
            problems.append(f"{name}: no language switcher line")

        skeletons[name] = [len(match.group(1)) for match in HEADING.finditer(text)]
        shapes[name] = (
            len(FENCE.findall(text)),
            len(TABLE_ROW.findall(text)),
            text.count("!["),
        )

    expected = {(ROOT / name).resolve() for name in FILES}
    for name, line in switchers.items():
        base = (ROOT / name).parent
        targets = {
            (base / target).resolve()
            for target in re.findall(r"\]\(([^)#]+\.md)\)", line)
        }
        if targets != expected:
            missing = sorted(str(path.relative_to(ROOT)) for path in expected - targets)
            extra = sorted(str(path.relative_to(ROOT)) for path in targets - expected)
            problems.append(
                f"{name}: switcher does not cover every README "
                f"(missing={missing}, unexpected={extra})"
            )

    baseline = FILES[0] if FILES[0] in skeletons else None
    if baseline:
        for name, skeleton in skeletons.items():
            if name != baseline and skeleton != skeletons[baseline]:
                problems.append(
                    f"{name}: heading skeleton {skeleton} != "
                    f"{baseline} {skeletons[baseline]}"
                )
        for name, shape in shapes.items():
            if name != baseline and shape != shapes[baseline]:
                problems.append(
                    f"{name}: structure (fences, table rows, images) {shape} != "
                    f"{baseline} {shapes[baseline]}"
                )

    for name, text in texts.items():
        anchors = {slug(match.group(2)) for match in HEADING.finditer(text)}
        for raw in ANCHOR_LINK.findall(text):
            if "\ufe0f" in raw:
                problems.append(f"{name}: anchor contains U+FE0F: {raw!r}")
            elif raw not in anchors and raw.lstrip("-") not in {
                anchor.lstrip("-") for anchor in anchors
            }:
                problems.append(f"{name}: dead anchor #{raw}")
        for target in set(MD_LINK.findall(text)):
            if not ((ROOT / name).parent / target).exists():
                problems.append(f"{name}: link to missing file {target}")

    if problems:
        for problem in problems:
            print(f"::error::{problem}", file=sys.stderr)
        return 1

    print(
        f"ok: {len(texts)} READMEs in sync "
        f"({skeletons[baseline]} heading skeleton, {shapes[baseline]} structure)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

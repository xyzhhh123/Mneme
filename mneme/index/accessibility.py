"""Parse accessibility-tree evidence into atomic searchable UI elements."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

_ROLE_LINE = re.compile(
    r"^(?P<indent>\s*)(?:\[[^\]]+\]\s*)?"
    r"(?P<role>[A-Za-z][A-Za-z0-9_-]*)"
    r"(?:\s+'(?P<name>(?:\\.|[^'])*)')?"
    r"(?P<rest>.*)$"
)
_VALUE = re.compile(r"(?:^|[, ])value=(?:'((?:\\.|[^'])*)'|([^,\s]+))")
_STATE = re.compile(r"^State:\s*(\d+)\s*$", re.MULTILINE)
_ROOT_TITLE = re.compile(r"RootWebArea\s+'((?:\\.|[^'])*)'")
_PRIVATE_USE = re.compile(r"[\ue000-\uf8ff]")
_PRIVATE_USE_ESCAPE = re.compile(r"\\u[e-f][0-9a-f]{3}", re.IGNORECASE)
_READONLY_PREFIX = "read only - cannot be modified"
_REQUIRED_PREFIX = "mandatory - must be populated before submit"
_CHANGED_PREFIX = "field value has changed since last update"

_INDEXED_ROLES = frozenset(
    {
        "button",
        "checkbox",
        "columnheader",
        "combobox",
        "gridcell",
        "heading",
        "link",
        "listitem",
        "menuitem",
        "option",
        "radio",
        "rowheader",
        "searchbox",
        "slider",
        "spinbutton",
        "switch",
        "tab",
        "textbox",
    }
)
_REGION_ROLES = frozenset(
    {
        "banner",
        "complementary",
        "dialog",
        "form",
        "group",
        "main",
        "navigation",
        "region",
        "table",
        "tabpanel",
    }
)


@dataclass(frozen=True, slots=True)
class AccessibilityElement:
    element_id: str
    parent_source_id: str
    session_id: str
    event_index: int
    evidence_line_number: int
    state_index: int | None
    page_title: str
    region: str
    role: str
    name: str
    value: str
    attributes_json: str
    required: bool
    readonly: bool
    disabled: bool
    element_order: int
    content: str
    context: str


def parse_accessibility_elements(
    *,
    parent_source_id: str,
    session_id: str,
    event_index: int,
    evidence_line_number: int,
    content: str,
) -> tuple[AccessibilityElement, ...]:
    marker = "Accessibility tree:"
    if marker not in content:
        return ()
    tree = content.split(marker, 1)[1].lstrip("\r\n")
    root_match = _ROOT_TITLE.search(tree)
    page_title = _clean_name(root_match.group(1)) if root_match else ""
    state_match = _STATE.search(content)
    state_index = int(state_match.group(1)) if state_match else None
    lines = tree.splitlines()
    region_stack: list[tuple[int, str]] = []
    candidates: list[AccessibilityElement] = []
    has_main = False
    order = 0

    for line_index, line in enumerate(lines):
        match = _ROLE_LINE.match(line)
        if match is None:
            continue
        indent = len(match.group("indent").expandtabs(4))
        while region_stack and region_stack[-1][0] >= indent:
            region_stack.pop()
        role = match.group("role").casefold()
        raw_name = _clean_name(match.group("name") or "")
        region = " > ".join(label for _, label in region_stack if label)

        if role in _REGION_ROLES:
            if role == "main":
                has_main = True
            label = raw_name or role
            region_stack.append((indent, label))
            continue
        if role not in _INDEXED_ROLES:
            continue

        rest = match.group("rest") or ""
        lowered = raw_name.casefold()
        readonly_prefix = _READONLY_PREFIX in lowered
        required_prefix = _REQUIRED_PREFIX in lowered
        changed_prefix = _CHANGED_PREFIX in lowered
        name = raw_name
        for prefix in (
            _READONLY_PREFIX,
            _REQUIRED_PREFIX,
            _CHANGED_PREFIX,
        ):
            name = re.sub(re.escape(prefix), "", name, flags=re.IGNORECASE).strip()
        name = _PRIVATE_USE.sub("", name)
        name = _PRIVATE_USE_ESCAPE.sub("", name)
        name = re.sub(r"\s+", " ", name)
        value_match = _VALUE.search(rest)
        value = ""
        if value_match:
            value = _clean_name(
                value_match.group(1) if value_match.group(1) is not None else value_match.group(2)
            )
        required = required_prefix or _has_flag(rest, "required")
        disabled = _has_flag(rest, "disabled", expected="true")
        readonly = readonly_prefix or "read only" in name.casefold()
        if changed_prefix:
            attributes_json = json.dumps(
                {"changed_since_last_update": True},
                sort_keys=True,
                separators=(",", ":"),
            )
        else:
            attributes_json = "{}"

        context_start = max(0, line_index - 5)
        context_end = min(len(lines), line_index + 6)
        context = "\n".join(lines[context_start:context_end])
        flags = [
            flag
            for flag, enabled in (
                ("required", required),
                ("readonly", readonly),
                ("disabled", disabled),
            )
            if enabled
        ]
        content_text = "\n".join(
            part
            for part in (
                f"page: {page_title}" if page_title else "",
                f"region: {region}" if region else "",
                f"role: {role}",
                f"name: {name}" if name else "",
                f"value: {value}" if value else "",
                f"flags: {' '.join(flags)}" if flags else "",
                f"order: {order}",
            )
            if part
        )
        candidates.append(
            AccessibilityElement(
                element_id=f"{parent_source_id}#ui-{order}",
                parent_source_id=parent_source_id,
                session_id=session_id,
                event_index=event_index,
                evidence_line_number=evidence_line_number,
                state_index=state_index,
                page_title=page_title,
                region=region,
                role=role,
                name=name,
                value=value,
                attributes_json=attributes_json,
                required=required,
                readonly=readonly,
                disabled=disabled,
                element_order=order,
                content=content_text,
                context=context[:2000],
            )
        )
        order += 1

    elements: list[AccessibilityElement] = []
    signatures: set[tuple[object, ...]] = set()
    for element in candidates:
        region = element.region.casefold()
        if has_main and "main" not in region and "dialog" not in region:
            continue
        signature = (
            element.page_title.casefold(),
            element.region.casefold(),
            element.role,
            element.name.casefold(),
            element.value.casefold(),
            element.required,
            element.readonly,
            element.disabled,
        )
        if signature in signatures:
            continue
        signatures.add(signature)
        elements.append(element)
    return tuple(elements)


def _clean_name(value: str) -> str:
    return (
        value.replace("\\'", "'")
        .replace('\\"', '"')
        .replace("\\n", "\n")
        .replace("\\t", "\t")
        .strip()
    )


def _has_flag(rest: str, name: str, *, expected: str | None = None) -> bool:
    if expected is None:
        return re.search(rf"(?:^|,\s*){re.escape(name)}(?:,|$)", rest, re.I) is not None
    return (
        re.search(
            rf"(?:^|,\s*){re.escape(name)}={re.escape(expected)}(?:,|$)",
            rest,
            re.I,
        )
        is not None
    )

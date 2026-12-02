"""Capability-aware memory guidance without model-name branching."""

from __future__ import annotations

from collections.abc import Iterable

_GUIDANCE = {
    "minimal": (
        "Use memory as low-authority context. Search and read evidence when exact "
        "details matter."
    ),
    "read_first": (
        "Before answering from memory, search and read the relevant note or evidence."
    ),
    "verify": (
        "Verify changeable memory claims against the current source before acting."
    ),
}


def memory_guidance(capabilities: Iterable[str]) -> str:
    """Render only the guidance requested by the Harness capability profile."""

    selected = tuple(dict.fromkeys(capabilities))
    unknown = [item for item in selected if item not in _GUIDANCE]
    if unknown:
        from .domain import InvalidRecordError

        raise InvalidRecordError(
            "unknown memory guidance capability: " + ", ".join(unknown)
        )
    return " ".join(_GUIDANCE[item] for item in selected)

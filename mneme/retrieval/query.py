"""Safe FTS query rendering and deterministic excerpts."""

from __future__ import annotations

import re

_QUERY_PARTS = re.compile(r'"[^"]*"|OR|[^\s]+', re.IGNORECASE)


def build_fts_query(query: str, *, match_mode: str = "all") -> str:
    """Render a conservative FTS5 query with AND groups and explicit OR."""

    if match_mode == "any":
        terms = query_terms(query)
        return " OR ".join(f'"{term}"' for term in terms)
    if match_mode != "all":
        raise ValueError("match_mode must be all or any")
    groups: list[list[str]] = [[]]
    for part in _QUERY_PARTS.findall(query):
        if part.casefold() == "or":
            if groups[-1]:
                groups.append([])
            continue
        term = _normalize_term(part)
        if not term:
            continue
        groups[-1].append(f'"{term}"')
    rendered = [
        " AND ".join(group)
        for group in groups
        if group
    ]
    return " OR ".join(rendered)


def query_terms(query: str) -> tuple[str, ...]:
    terms: list[str] = []
    for part in _QUERY_PARTS.findall(query):
        if part.casefold() == "or":
            continue
        term = _normalize_term(part)
        if term:
            terms.append(term)
    return tuple(dict.fromkeys(terms))


def make_excerpt(content: str, query: str, max_chars: int) -> str:
    if len(content) <= max_chars:
        return content
    terms = query_terms(query)
    lowered = content.casefold()
    positions = [
        position
        for term in terms
        if (position := lowered.find(term.casefold())) >= 0
    ]
    anchor = min(positions, default=0)
    start = max(0, anchor - max_chars // 3)
    end = min(len(content), start + max_chars)
    start = max(0, end - max_chars)
    excerpt = content[start:end]
    if start:
        excerpt = "..." + excerpt
    if end < len(content):
        excerpt += "..."
    return excerpt


def _normalize_term(value: str) -> str:
    term = value.strip()
    if term.startswith('"') and term.endswith('"'):
        term = term[1:-1]
    term = term.replace('"', "").replace("*", "").strip()
    return "" if not term else term

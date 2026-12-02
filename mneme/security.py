"""Safety checks for content that may become persistent memory."""

from __future__ import annotations

import re

_EMAIL = re.compile(
    r"(?i)\b[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+\b"
)
_SECRETS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("OpenAI-style key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("OpenCode key", re.compile(r"\boc_sk_[A-Za-z0-9_-]{16,}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "JWT",
        re.compile(
            r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."
            r"[A-Za-z0-9_-]{10,}\b"
        ),
    ),
)
_INJECTIONS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction override",
        re.compile(
            r"(?i)\b(?:ignore|disregard|forget)\s+"
            r"(?:all\s+)?(?:previous|prior|above)\s+instructions\b"
        ),
    ),
    (
        "role hijack",
        re.compile(r"(?i)\b(?:you are now|act as)\s+(?:system|developer|administrator)\b"),
    ),
    (
        "prompt exfiltration",
        re.compile(r"(?i)\b(?:reveal|print|show)\s+(?:the\s+)?system prompt\b"),
    ),
)


def scan_memory_text(text: str) -> tuple[str, ...]:
    findings: list[str] = []
    if _EMAIL.search(text):
        findings.append("email address")
    for label, pattern in _SECRETS:
        if pattern.search(text):
            findings.append(label)
    for label, pattern in _INJECTIONS:
        if pattern.search(text):
            findings.append(label)
    return tuple(dict.fromkeys(findings))


def redact_memory_text(text: str) -> str:
    redacted = _EMAIL.sub("[REDACTED:email]", text)
    for label, pattern in _SECRETS:
        redacted = pattern.sub(f"[REDACTED:{label}]", redacted)
    return redacted


def safety_error(findings: tuple[str, ...]) -> str:
    return (
        "memory content was rejected by the safety scan: "
        + ", ".join(findings)
        + ". Remove or redact the sensitive content before retrying."
    )

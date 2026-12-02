"""Append-only JSONL evidence storage."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..domain import EvidenceRef, InvalidRecordError, RecordNotFound
from ..security import redact_memory_text
from .hashing import sha256_text
from .locking import exclusive_lock
from .workspace import ScopeWorkspace

_SAFE_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class EvidenceLog:
    """One append-only evidence file per session."""

    def __init__(self, workspace: ScopeWorkspace) -> None:
        self.workspace = workspace
        self.workspace.prepare()

    def append(
        self,
        session_id: str,
        content: str,
        *,
        kind: str = "event",
        metadata: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> EvidenceRef:
        if not isinstance(content, str):
            raise InvalidRecordError("evidence content must be a string")
        content = redact_memory_text(content)
        if not isinstance(kind, str) or not kind.strip():
            raise InvalidRecordError("evidence kind must be a non-empty string")
        moment = now or datetime.now(timezone.utc)
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise InvalidRecordError("now must be timezone-aware")
        moment = moment.astimezone(timezone.utc)

        path = self._session_path(session_id)
        with exclusive_lock(path.with_suffix(".lock")):
            event_index = self._next_event_index(path)
            content_hash = sha256_text(content)
            payload = {
                "event_index": event_index,
                "kind": kind,
                "content": content,
                "content_hash": content_hash,
                "created_at": moment.isoformat(),
                "metadata": metadata or {},
            }
            encoded = (
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    sort_keys=True,
                )
                + "\n"
            ).encode("utf-8")
            with path.open("ab") as handle:
                handle.write(encoded)
                handle.flush()
                os.fsync(handle.fileno())

        return EvidenceRef(
            source_id=f"session:{session_id}#event-{event_index}",
            session_id=session_id,
            event_index=event_index,
            content_hash=content_hash,
        )

    def read(self, ref: EvidenceRef) -> dict[str, Any]:
        path = self._session_path(ref.session_id)
        if not path.exists():
            raise RecordNotFound(f"evidence file for session {ref.session_id!r} not found")

        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                payload = json.loads(line)
                if payload.get("event_index") != ref.event_index:
                    continue
                if payload.get("content_hash") != ref.content_hash:
                    raise RecordNotFound("evidence hash does not match the stored event")
                return payload
        raise RecordNotFound(f"evidence event {ref.event_index} was not found")

    def _next_event_index(self, path: Path) -> int:
        if not path.exists():
            return 0
        last = -1
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                payload = json.loads(line)
                index = payload.get("event_index")
                if not isinstance(index, int) or index < 0:
                    raise InvalidRecordError("evidence file contains an invalid event index")
                last = index
        return last + 1

    def _session_path(self, session_id: str) -> Path:
        if _SAFE_SESSION.fullmatch(session_id) is None:
            raise InvalidRecordError("session_id contains unsupported path characters")
        return self.workspace.ensure_safe_path(
            self.workspace.evidence_dir / f"{session_id}.jsonl"
        )

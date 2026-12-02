"""Filesystem layout for one memory scope."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ..domain import InvalidRecordError, MemoryScope

_UNSAFE_LABEL = re.compile(r"[^a-z0-9._-]+")
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _stable_segment(value: str) -> str:
    label = _UNSAFE_LABEL.sub("-", value.casefold()).strip("._-")[:48]
    digest = hashlib.sha256(value.casefold().encode("utf-8")).hexdigest()[:12]
    return f"{label or 'scope'}-{digest}"


def scope_directory(home: str | Path, scope: MemoryScope, scope_id: str) -> Path:
    """Return the isolated directory for one global, project, or thread scope."""

    if not isinstance(scope, MemoryScope):
        raise InvalidRecordError("scope must be a MemoryScope")
    if not isinstance(scope_id, str) or not scope_id.strip():
        raise InvalidRecordError("scope_id must be a non-empty string")

    root = Path(home).expanduser().resolve()
    if scope is MemoryScope.GLOBAL:
        return root / "global"
    group = "projects" if scope is MemoryScope.PROJECT else "threads"
    return root / group / _stable_segment(scope_id)


@dataclass(frozen=True, slots=True)
class ScopeWorkspace:
    """Concrete paths owned by one memory scope."""

    root: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "root", Path(self.root).expanduser().resolve())

    @classmethod
    def for_scope(
        cls,
        home: str | Path,
        scope: MemoryScope,
        scope_id: str,
    ) -> ScopeWorkspace:
        return cls(scope_directory(home, scope, scope_id))

    @property
    def notes_dir(self) -> Path:
        return self.root / "notes"

    @property
    def topics_dir(self) -> Path:
        return self.root / "topics"

    @property
    def wiki_dir(self) -> Path:
        return self.root / "wiki"

    @property
    def playbooks_dir(self) -> Path:
        return self.root / "playbooks"

    @property
    def inbox_dir(self) -> Path:
        return self.root / "inbox"

    @property
    def memory_index_path(self) -> Path:
        return self.ensure_safe_path(self.root / "MEMORY.md")

    @property
    def archive_dir(self) -> Path:
        return self.root / "archive"

    @property
    def evidence_dir(self) -> Path:
        return self.root / "evidence" / "sessions"

    @property
    def meta_dir(self) -> Path:
        return self.root / ".meta"

    @property
    def revisions_dir(self) -> Path:
        return self.meta_dir / "revisions"

    @property
    def dream_jobs_dir(self) -> Path:
        return self.meta_dir / "dream-jobs"

    @property
    def db_path(self) -> Path:
        return self.meta_dir / "memory.sqlite"

    @property
    def lock_path(self) -> Path:
        return self.meta_dir / "scope.lock"

    def prepare(self) -> None:
        for path in (
            self.notes_dir,
            self.topics_dir,
            self.wiki_dir,
            self.playbooks_dir,
            self.inbox_dir,
            self.archive_dir,
            self.evidence_dir,
            self.meta_dir,
            self.revisions_dir,
            self.dream_jobs_dir,
        ):
            self.ensure_safe_path(path)
            path.mkdir(parents=True, exist_ok=True)

    def note_path(self, relative_path: str) -> Path:
        normalized = self._validate_relative(relative_path)
        return self.ensure_safe_path(self.root / normalized)

    def revision_path(self, note_id: str, revision: int) -> Path:
        if _SAFE_ID.fullmatch(note_id) is None:
            raise InvalidRecordError("note_id contains unsupported path characters")
        if revision < 1:
            raise InvalidRecordError("revision must be at least 1")
        return self.ensure_safe_path(
            self.revisions_dir / note_id / f"{revision:06d}.md"
        )

    def ensure_safe_path(self, path: str | Path) -> Path:
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        lexical = candidate
        resolved_parent = candidate.parent.resolve()
        root = self.root.resolve()
        if resolved_parent != root and root not in resolved_parent.parents:
            raise InvalidRecordError("memory path escapes the scope workspace")
        current = root
        try:
            relative = candidate.relative_to(self.root)
        except ValueError as exc:
            raise InvalidRecordError("memory path escapes the scope workspace") from exc
        for part in relative.parts:
            current = current / part
            if current.exists() and current.is_symlink():
                raise InvalidRecordError("memory paths cannot use symbolic links")
        return lexical

    @staticmethod
    def _validate_relative(relative_path: str) -> PurePosixPath:
        path = PurePosixPath(relative_path)
        if (
            not relative_path
            or path.is_absolute()
            or ".." in path.parts
            or "\\" in relative_path
        ):
            raise InvalidRecordError("note path must stay inside the scope workspace")
        if path.parts and path.parts[0] == ".meta":
            raise InvalidRecordError("note path cannot enter .meta")
        if path.parts and path.parts[0] == "evidence":
            raise InvalidRecordError("note path cannot enter evidence")
        return path

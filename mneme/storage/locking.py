"""Small cross-process lock used for one scope or evidence file."""

from __future__ import annotations

import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.RLock] = {}
_HELD = threading.local()


@contextmanager
def exclusive_lock(path: str | Path) -> Iterator[None]:
    """Hold a thread and process lock for the given lock file."""

    lock_path = Path(path).expanduser().resolve()
    key = str(lock_path).casefold()
    with _LOCKS_GUARD:
        thread_lock = _THREAD_LOCKS.setdefault(key, threading.RLock())

    with thread_lock:
        held = getattr(_HELD, "paths", None)
        if held is None:
            held = {}
            _HELD.paths = held
        if key in held:
            held[key] += 1
            try:
                yield
            finally:
                held[key] -= 1
                if held[key] == 0:
                    del held[key]
            return
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as handle:
            if os.name == "nt":
                import msvcrt

                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    held[key] = 1
                    from .dream_snapshot import recover_scope_transaction

                    recover_scope_transaction(lock_path)
                    yield
                finally:
                    held.pop(key, None)
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    held[key] = 1
                    from .dream_snapshot import recover_scope_transaction

                    recover_scope_transaction(lock_path)
                    yield
                finally:
                    held.pop(key, None)
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

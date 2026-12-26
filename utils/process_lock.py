"""Locks between SPADRA processes, through ``portalocker`` (a core SLAI dependency; ``src/functions/functions_memory.py`` uses it the same way). The operating system frees a lock
when its holder dies, so a lock that can be taken is proof that nobody is still doing the work it guards."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

__all__ = ["LockBusy", "available", "process_lock", "hold", "is_held"]


class LockBusy(RuntimeError):
    """Another process (or another holder in this one) kept the lock past the time allowed."""


def available() -> bool:
    try:
        import portalocker                                                    # noqa: F401
    except ImportError:
        return False
    return True


def hold(path: Path | str, timeout: float = 0.0):
    """Take the lock and return it; the caller keeps it until ``release()``, and the system frees it when the process ends."""
    import portalocker
    lock = portalocker.Lock(str(path), mode="a", timeout=timeout, check_interval=0.02, fail_when_locked=False, flags=portalocker.LOCK_EX | portalocker.LOCK_NB)
    try:
        lock.acquire()
    except portalocker.exceptions.LockException as exc:
        raise LockBusy(f"{Path(path).name} is held by another process") from exc
    return lock


@contextmanager
def process_lock(path: Path | str, timeout: float) -> Iterator[None]:
    lock = hold(path, timeout)
    try:
        yield
    finally:
        lock.release()


def is_held(path: Path | str) -> bool:
    """Whether a living holder has the lock. A file that does not exist is held by nobody."""
    if not Path(path).is_file():
        return False
    try:
        hold(path).release()
    except LockBusy:
        return True
    return False

"""Cross-process file lock for preventing overlapping browser jobs."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import IO


@dataclass
class LockHandle:
    path: Path
    _fh: IO[bytes] | None

    @property
    def acquired(self) -> bool:
        return self._fh is not None

    def release(self) -> None:
        fh = self._fh
        if fh is None:
            return
        self._fh = None
        try:
            _unlock_file(fh)
        finally:
            try:
                fh.close()
            except OSError:
                pass


def _lock_file(fh: IO[bytes]) -> None:
    if os.name == "nt":
        import msvcrt

        fh.seek(0)
        # Lock 1 byte. LK_NBLCK raises OSError if already locked.
        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        return
    import fcntl

    fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(fh: IO[bytes]) -> None:
    if os.name == "nt":
        import msvcrt

        try:
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            # If unlocking fails, closing the handle still releases on Windows.
            pass
        return
    import fcntl

    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def acquire_job_lock(
    path: str | Path,
    timeout_s: float = 10.0,
    poll_s: float = 0.25,
) -> LockHandle | None:
    """Acquire an exclusive cross-process lock, or return None after timeout.

    The returned handle must be released by the caller. Returning None allows
    jobs to skip cleanly when another browser job is already running.
    """

    lock_path = Path(path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = lock_path.open("a+b")
    try:
        # Ensure file has at least 1 byte for msvcrt region locking.
        fh.seek(0, os.SEEK_END)
        if fh.tell() == 0:
            fh.write(b"\0")
            fh.flush()
    except OSError:
        fh.close()
        raise

    deadline = time.monotonic() + max(0.0, float(timeout_s))
    poll = max(0.01, float(poll_s))
    while True:
        try:
            _lock_file(fh)
            return LockHandle(path=lock_path, _fh=fh)
        except OSError:
            if time.monotonic() >= deadline:
                try:
                    fh.close()
                except OSError:
                    pass
                return None
            time.sleep(poll)

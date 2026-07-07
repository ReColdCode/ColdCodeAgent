from __future__ import annotations

import threading
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager


class AgentRunLocks:
    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._locks: dict[str, threading.RLock] = defaultdict(threading.RLock)

    @contextmanager
    def acquire(self, run_id: str) -> Iterator[None]:
        with self._guard:
            lock = self._locks[run_id]
        lock.acquire()
        try:
            yield
        finally:
            lock.release()


agent_run_locks = AgentRunLocks()

"""A limit on how often one user can ask for something that takes the server real work."""

import threading
import time
from collections import deque
from collections.abc import Callable
from uuid import UUID


class PerUserLimit:
    """At most `calls` in any `seconds`, per user. Kept in memory, so each of the service's
    instances (two at most) counts on its own: it stops a stuck button or a script, and needs no
    table. Only signed-in users get here, so it holds one short list for each."""

    def __init__(
        self, calls: int, seconds: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._calls, self._seconds, self._clock = calls, seconds, clock
        self._recent: dict[UUID, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, user_id: UUID) -> bool:
        now = self._clock()
        with self._lock:
            recent = self._recent.setdefault(user_id, deque())
            while recent and now - recent[0] >= self._seconds:
                recent.popleft()
            if len(recent) >= self._calls:
                return False
            recent.append(now)
            return True

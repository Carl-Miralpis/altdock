"""When each client is due a keep-alive nudge. Pure scheduling: no Windows calls here."""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass

from altdock.windows import DEFAULT_KEY


@dataclass(frozen=True, slots=True)
class KeepAlivePolicy:
    interval: float = 480.0  # 8 minutes: two chances before Roblox's 20-minute idle limit
    jitter: float = 0.2  # +/-20%, so clients don't all fire at the same moment
    action: str = DEFAULT_KEY  # the key to tap: "space", or one letter/digit
    user_idle_required: float = 3.0  # don't steal focus while you are typing or clicking
    defer_step: float = 10.0
    max_defer: float = 120.0  # after this long, nudge anyway
    retry_after_failure: float = 60.0


class KeepAliveScheduler:
    def __init__(
        self,
        policy: KeepAlivePolicy,
        *,
        rng: Callable[[], float] = random.random,  # noqa: S311 - timing jitter, not security
    ) -> None:
        self._policy = policy
        self._rng = rng
        self._next: dict[int, float] = {}
        self._deferred: dict[int, float] = {}

    def _interval(self) -> float:
        spread = (self._rng() * 2 - 1) * self._policy.jitter
        return self._policy.interval * (1 + spread)

    def register(self, key: int, now: float) -> None:
        self._next[key] = now + self._interval()
        self._deferred.pop(key, None)

    def unregister(self, key: int) -> None:
        self._next.pop(key, None)
        self._deferred.pop(key, None)

    def due(self, now: float) -> int | None:
        """The client most overdue for a nudge (at most one at a time), or ``None``."""
        ready = [(when, key) for key, when in self._next.items() if when <= now]
        return min(ready)[1] if ready else None

    def user_is_active(self, key: int, now: float, idle_seconds: float) -> bool:
        """Postpone the nudge if you are busy. Returns True when it was postponed."""
        if idle_seconds >= self._policy.user_idle_required:
            return False
        waited = self._deferred.get(key, 0.0)
        if waited >= self._policy.max_defer:
            return False  # waited long enough: nudge anyway
        self._deferred[key] = waited + self._policy.defer_step
        self._next[key] = now + self._policy.defer_step
        return True

    def done(self, key: int, now: float, ok: bool) -> None:
        self._deferred.pop(key, None)
        self._next[key] = now + (self._interval() if ok else self._policy.retry_after_failure)

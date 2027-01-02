"""Thread-safe in-memory sliding-window rate limiter for auth endpoints (#83)."""

from collections import deque
import math
import threading
import time
from typing import Deque, Dict, Optional, Tuple

from engramvault.config import _env


def _int_env(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(_env(name, str(default))))
    except ValueError:
        return default


class AuthRateLimiter:
    """Bounds failed authentication attempts per (scope, client_ip) with bounded memory."""

    MAX_TRACKED_KEYS = 4096

    def __init__(
        self,
        max_attempts: Optional[int] = None,
        window_seconds: Optional[int] = None,
        lockout_seconds: Optional[int] = None,
    ):
        self.max_attempts = (
            max(1, int(max_attempts))
            if max_attempts is not None
            else _int_env("AUTH_RATE_LIMIT_MAX", 10, 1)
        )
        self.window_seconds = (
            max(10, int(window_seconds))
            if window_seconds is not None
            else _int_env("AUTH_RATE_LIMIT_WINDOW_SEC", 300, 10)
        )
        self.lockout_seconds = (
            max(10, int(lockout_seconds))
            if lockout_seconds is not None
            else _int_env("AUTH_LOCKOUT_SEC", 300, 10)
        )
        self._lock = threading.Lock()
        self._failures: Dict[Tuple[str, str], Deque[float]] = {}
        self._blocked_until: Dict[Tuple[str, str], float] = {}

    def _prune_unlocked(self, now: float) -> None:
        cutoff = now - self.window_seconds
        expired_blocks = [k for k, until in self._blocked_until.items() if until <= now]
        for k in expired_blocks:
            self._blocked_until.pop(k, None)

        empty_keys = []
        for k, dq in self._failures.items():
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if not dq:
                empty_keys.append(k)
        for k in empty_keys:
            self._failures.pop(k, None)

        if len(self._failures) > self.MAX_TRACKED_KEYS:
            oldest = sorted(self._failures.items(), key=lambda item: item[1][-1])
            for k, _ in oldest[: len(self._failures) - self.MAX_TRACKED_KEYS]:
                self._failures.pop(k, None)
                self._blocked_until.pop(k, None)

    def check(self, scope: str, client_ip: str, now: Optional[float] = None) -> Optional[int]:
        """Returns Retry-After seconds if blocked, else None."""
        ts = time.monotonic() if now is None else float(now)
        key = (scope, client_ip or "unknown")
        with self._lock:
            self._prune_unlocked(ts)
            until = self._blocked_until.get(key)
            if until is not None and until > ts:
                return max(1, int(math.ceil(until - ts)))
            return None

    def record_failure(self, scope: str, client_ip: str, now: Optional[float] = None) -> Optional[int]:
        """Records a failed auth attempt and returns Retry-After seconds if threshold reached."""
        ts = time.monotonic() if now is None else float(now)
        key = (scope, client_ip or "unknown")
        with self._lock:
            self._prune_unlocked(ts)
            dq = self._failures.setdefault(key, deque())
            dq.append(ts)
            if len(dq) >= self.max_attempts:
                until = ts + self.lockout_seconds
                self._blocked_until[key] = until
                return max(1, int(math.ceil(until - ts)))
            return None

    def record_success(self, scope: str, client_ip: str) -> None:
        key = (scope, client_ip or "unknown")
        with self._lock:
            self._failures.pop(key, None)
            self._blocked_until.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._failures.clear()
            self._blocked_until.clear()

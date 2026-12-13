"""Fault tolerance for every outside call (Gemini, embeddings, MCP).

- Deadline:  one time budget per chat request; nothing starts after it has run out.
- retry():   exponential backoff with jitter, only for transient errors (429, 5xx, timeouts, connection).
- Breaker:   a circuit breaker per dependency. After `threshold` failures in a row it opens and calls
             are skipped (fail fast) until `cooldown` seconds pass; then one trial call is let through.
Callers degrade instead of failing: model -> next model in the chain -> engine answer; embeddings ->
lexical search; MCP -> in-process tools.
"""
from __future__ import annotations

import random
import threading
import time

TRANSIENT = ("429", "500", "502", "503", "504", "RESOURCE_EXHAUSTED", "UNAVAILABLE", "DEADLINE_EXCEEDED",
             "INTERNAL", "timed out", "Timeout", "timeout", "Connection", "connection", "ServerError", "overloaded")


class Unavailable(RuntimeError):
    """A dependency is skipped (breaker open or deadline spent)."""


def is_transient(err: BaseException) -> bool:
    text = f"{type(err).__name__} {err}"
    return any(t in text for t in TRANSIENT)


class Deadline:
    def __init__(self, seconds: float):
        self.end = time.monotonic() + seconds

    def remaining(self) -> float:
        return max(0.0, self.end - time.monotonic())

    def expired(self) -> bool:
        return self.remaining() <= 0


class Breaker:
    def __init__(self, name: str, threshold: int = 4, cooldown: float = 30.0):
        self.name, self.threshold, self.cooldown = name, threshold, cooldown
        self.failures = 0
        self.opened_at: float | None = None
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            if self.opened_at is None:
                return True
            if time.monotonic() - self.opened_at >= self.cooldown:
                return True  # half-open: let one trial through
            return False

    def success(self):
        with self.lock:
            self.failures, self.opened_at = 0, None

    def failure(self):
        with self.lock:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = time.monotonic()

    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        return "half-open" if time.monotonic() - self.opened_at >= self.cooldown else "open"


_breakers: dict[str, Breaker] = {}


def breaker(name: str) -> Breaker:
    if name not in _breakers:
        _breakers[name] = Breaker(name)
    return _breakers[name]


def breaker_states() -> dict[str, str]:
    return {k: b.state() for k, b in _breakers.items()}


def call(name: str, fn, *, attempts: int = 3, base: float = 0.5, deadline: Deadline | None = None):
    """Run fn() behind breaker `name`, retrying transient errors with backoff. Returns (result, tries)."""
    b = breaker(name)
    if not b.allow():
        raise Unavailable(f"{name}: circuit open")
    last: BaseException | None = None
    for i in range(attempts):
        if deadline is not None and deadline.expired():
            raise Unavailable(f"{name}: deadline spent")
        try:
            out = fn()
            b.success()
            return out, i + 1
        except Exception as err:  # noqa: BLE001 - classified below
            last = err
            if not is_transient(err):
                b.failure()
                raise
            if i == attempts - 1:
                break
            wait = base * (2 ** i) + random.uniform(0, base / 2)
            if deadline is not None:
                wait = min(wait, max(0.0, deadline.remaining() - 0.5))
            time.sleep(wait)
    b.failure()
    raise last  # type: ignore[misc]

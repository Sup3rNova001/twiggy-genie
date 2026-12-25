"""Pacing and retry rules for evals that run against a rate-limited model provider.

The hosted Genie uses a free-tier Gemini key (about 15 requests a minute per model), so a sequential eval gets
429s unless it spaces its turns. Retries are only for provider errors, where the agent produced no answer. A
wrong answer is never retried, so retrying cannot inflate task success.
"""

import asyncio
import collections
import random
import time


class Pacer:
    """Sliding window over estimated model calls (one per tool round plus the reply, for each chat turn)."""

    def __init__(self, rpm: int = 0, headroom: int = 8, window: float = 62.0) -> None:
        self.rpm = rpm
        self.headroom = headroom
        self.window = window
        self.waited_s = 0.0
        self._calls: collections.deque[tuple[float, int]] = collections.deque()

    def _used(self, now: float) -> int:
        while self._calls and now - self._calls[0][0] > self.window:
            self._calls.popleft()
        return sum(n for _, n in self._calls)

    def delay(self, now: float, need: int) -> float:
        """Seconds until `need` more model calls fit under the budget; 0 when they fit now."""
        used = self._used(now)
        if used + need <= self.rpm:
            return 0.0
        for at, calls in self._calls:  # oldest first
            used -= calls
            if used + need <= self.rpm:
                return max(at + self.window - now, 0.0) + 0.05
        return 0.0

    async def wait(self) -> None:
        """Block until a worst-case turn (`headroom` model calls) fits under the budget. rpm 0 disables."""
        if self.rpm <= 0:
            return
        need = min(self.headroom, self.rpm)
        started = time.monotonic()
        while True:
            pause = self.delay(time.monotonic(), need)
            if not pause:
                break
            await asyncio.sleep(pause)
        self.waited_s += time.monotonic() - started

    def record(self, model_calls: int, now: float | None = None) -> None:
        if model_calls > 0 and self.rpm > 0:
            self._calls.append((time.monotonic() if now is None else now, model_calls))

    def reset(self) -> None:
        self._calls.clear()


pacer = Pacer()


def retry_delay(
    retry_after: float | None, attempt: int, base: float = 15.0, cap: float = 120.0, jitter: float = 3.0
) -> float:
    """Seconds to wait before re-running an intent after a provider error; at least the server's hint."""
    backoff = min(cap, base * 2 ** (attempt - 1))
    return max(float(retry_after or 0), backoff) + random.uniform(0, jitter)

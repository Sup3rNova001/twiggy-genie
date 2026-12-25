"""Keeps a Genie turn alive through transient model-provider failures (rate limits, 5xx, timeouts)."""

import asyncio
import logging
import math
import random
import re
import time
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass

import httpx

from app.agent.events import emit
from app.core.config import get_settings

logger = logging.getLogger(__name__)

TRANSIENT_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504, 529})
MAX_HINT_SECONDS = 120
_TRANSIENT_WORDS = ("unavailable", "resource_exhausted", "overloaded", "high demand", "deadline exceeded")
# Gemini writes "Please retry in 37.2s" in the message and "retryDelay: '37s'" in the error details.
_SERVER_HINT = re.compile(r"retry(?:\s+in|delay)\W{0,6}(\d+(?:\.\d+)?)\s*s", re.IGNORECASE)


class ModelNotConfigured(RuntimeError):
    """The server has no model credentials."""


@dataclass(frozen=True)
class AgentError:
    """What the user is told when a turn fails: never the provider's raw error text."""

    code: str
    message: str
    retryable: bool
    retry_after: int | None = None


def _chain(exc: BaseException | None) -> Iterator[BaseException]:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def _text(exc: BaseException) -> str:
    return " ".join(str(err) for err in _chain(exc)).lower()


def status_of(exc: BaseException) -> int | None:
    """The HTTP status behind an error, however many wrappers sit around it."""
    for err in _chain(exc):
        response = getattr(err, "response", None)
        for value in (getattr(err, "status_code", None), getattr(err, "code", None)):
            if isinstance(value, int) and 100 <= value <= 599:
                return value
        value = getattr(response, "status_code", None)
        if isinstance(value, int) and 100 <= value <= 599:
            return value
    return None


def is_transient(exc: BaseException) -> bool:
    if any(isinstance(err, (TimeoutError, ConnectionError, httpx.TransportError)) for err in _chain(exc)):
        return True
    if (status := status_of(exc)) is not None:
        return status in TRANSIENT_STATUS
    return any(word in _text(exc) for word in _TRANSIENT_WORDS)


def retry_hint(exc: BaseException) -> float | None:
    """Seconds the provider asked us to wait (Retry-After header or the 'retry in Ns' text)."""
    for err in _chain(exc):
        headers = getattr(getattr(err, "response", None), "headers", None)
        try:
            if headers is not None and (value := headers.get("retry-after")) is not None:
                return float(value)
        except (TypeError, ValueError):
            pass
        if match := _SERVER_HINT.search(str(err)):
            return float(match.group(1))
    return None


def describe(exc: BaseException) -> AgentError:
    status = status_of(exc)
    if isinstance(exc, ModelNotConfigured) or status in (401, 403):
        return AgentError(
            "MODEL_UNAVAILABLE", "Genie's AI model isn't available on this server right now.", False
        )
    if status == 429 or "resource_exhausted" in _text(exc):
        wait = min(MAX_HINT_SECONDS, math.ceil(retry_hint(exc) or 30))
        return AgentError(
            "MODEL_RATE_LIMITED",
            f"Genie is getting a lot of requests right now. Please try again in about {wait} seconds.",
            True,
            wait,
        )
    if is_transient(exc):
        return AgentError(
            "MODEL_BUSY", "Genie is temporarily unavailable. Please try again in a few seconds.", True, 5
        )
    return AgentError(
        "AGENT_ERROR",
        "Something went wrong while Genie was working on that. Check your cart and orders, then try again.",
        False,
    )


class ResilientModel:
    """Retries a chat model call on transient failures, with an optional fallback model.

    The attempts alternate between the primary and the fallback model. Moving to the fallback is
    immediate (it has its own quota); returning to the primary waits with jittered exponential backoff,
    never less than the provider's own hint. A turn never waits past `llm_retry_budget_seconds`.
    """

    def __init__(
        self,
        primary,
        fallback=None,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self._models = [primary] if fallback is None else [primary, fallback]
        self._sleep = sleep
        self._clock = clock

    async def ainvoke(self, messages):
        settings = get_settings()
        attempts = max(1, settings.llm_max_attempts)
        started = self._clock()
        attempt = 0
        while True:
            attempt += 1
            try:
                return await self._models[(attempt - 1) % len(self._models)].ainvoke(messages)
            except Exception as exc:
                if attempt >= attempts or not is_transient(exc):
                    raise
                switching = attempt % len(self._models) != 0
                delay = 0.0 if switching else self._backoff(attempt, exc)
                if self._clock() - started + delay > settings.llm_retry_budget_seconds:
                    raise  # the provider asked for longer than a turn may wait
                logger.warning("model call failed (%s); attempt %d of %d next", exc, attempt + 1, attempts)
                emit("replace", {"text": ""})  # drop anything a failed streaming attempt already showed
                emit(
                    "retrying",
                    {
                        "attempt": attempt + 1,
                        "of": attempts,
                        "retry_in": round(delay, 1),
                        "message": "Trying a backup model…"
                        if switching
                        else f"The AI model is busy. Retrying in {math.ceil(delay)}s…",
                    },
                )
                if delay:
                    await self._sleep(delay)

    def _backoff(self, attempt: int, exc: BaseException) -> float:
        settings = get_settings()
        cycle = (attempt - 1) // len(self._models)
        ceiling = min(settings.llm_retry_max_seconds, settings.llm_retry_base_seconds * 2**cycle)
        jittered = ceiling / 2 + random.uniform(0, ceiling / 2)
        return max(jittered, retry_hint(exc) or 0.0)

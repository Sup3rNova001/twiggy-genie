"""Retry policy for transient model failures: what counts as transient, how long to wait, when to give up."""

import httpx
import pytest
from google.genai import errors

from app.agent.resilience import (
    ModelNotConfigured,
    ResilientModel,
    describe,
    is_transient,
    retry_hint,
    status_of,
)
from app.core.config import get_settings


def api_error(cls, code, status, message="provider says no"):
    return cls(code, {"error": {"code": code, "message": message, "status": status}})


def busy():
    return api_error(
        errors.ServerError, 503, "UNAVAILABLE", "This model is currently experiencing high demand."
    )


def quota(message="Quota exceeded."):
    return api_error(errors.ClientError, 429, "RESOURCE_EXHAUSTED", message)


def wrapped(outer, cause):
    outer.__cause__ = cause
    return outer


class Flaky:
    """Raises each queued failure in turn, then returns `result`."""

    def __init__(self, *failures, result="ok"):
        self.failures, self.result, self.calls = list(failures), result, 0

    async def ainvoke(self, _messages):
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return self.result


def resilient(primary, fallback=None):
    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)

    return ResilientModel(primary, fallback, sleep=sleep), sleeps


@pytest.mark.parametrize(
    "exc",
    [
        busy(),
        quota(),
        api_error(errors.ServerError, 500, "INTERNAL"),
        httpx.ReadTimeout("slow"),
        ConnectionResetError(),
        TimeoutError(),
        wrapped(RuntimeError("Error calling model"), busy()),
        RuntimeError("503 UNAVAILABLE. This model is currently experiencing high demand"),
    ],
    ids=lambda e: type(e).__name__,
)
def test_overload_timeouts_and_dropped_connections_are_transient(exc):
    assert is_transient(exc)


@pytest.mark.parametrize(
    "exc",
    [
        api_error(errors.ClientError, 400, "INVALID_ARGUMENT"),
        api_error(errors.ClientError, 403, "PERMISSION_DENIED"),
        api_error(errors.ClientError, 404, "NOT_FOUND"),
        ValueError("bad tool schema"),
        KeyError("oops"),
    ],
    ids=lambda e: type(e).__name__,
)
def test_bad_requests_and_bugs_are_not_transient(exc):
    assert not is_transient(exc)


def test_the_status_is_found_behind_wrappers():
    assert status_of(wrapped(RuntimeError("outer"), busy())) == 503
    assert status_of(ValueError("no status anywhere")) is None


def test_provider_hints_are_read_from_the_message_the_details_and_the_header():
    assert retry_hint(quota("Please retry in 37.5s.")) == 37.5
    details = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "12s"}
    detailed = errors.ClientError(
        429,
        {
            "error": {
                "code": 429,
                "message": "slow down",
                "status": "RESOURCE_EXHAUSTED",
                "details": [details],
            }
        },
    )
    assert retry_hint(detailed) == 12.0
    response = httpx.Response(503, headers={"Retry-After": "7"}, request=httpx.Request("POST", "http://x"))
    assert retry_hint(httpx.HTTPStatusError("busy", request=response.request, response=response)) == 7.0
    assert retry_hint(ValueError("nothing to see")) is None


def test_users_are_told_what_to_do_without_the_providers_raw_text():
    limited = describe(quota("Quota exceeded for metric generate_content_free_tier_requests. retry in 37.5s"))
    assert (limited.code, limited.retryable, limited.retry_after) == ("MODEL_RATE_LIMITED", True, 38)
    overloaded = describe(busy())
    assert (overloaded.code, overloaded.retryable) == ("MODEL_BUSY", True)
    for text in (limited.message, overloaded.message):
        assert not any(leak in text for leak in ("503", "429", "Quota", "demand", "RESOURCE", "metric"))
    missing = describe(ModelNotConfigured("GEMINI_API_KEY is not configured"))
    assert (missing.code, missing.retryable) == (
        "MODEL_UNAVAILABLE",
        False,
    ) and "GEMINI" not in missing.message
    assert describe(api_error(errors.ClientError, 403, "PERMISSION_DENIED")).code == "MODEL_UNAVAILABLE"
    bug = describe(ValueError("bad tool schema"))
    assert (bug.code, bug.retryable) == ("AGENT_ERROR", False) and "schema" not in bug.message


async def test_transient_failures_are_retried_with_growing_jittered_waits():
    flaky = Flaky(busy(), busy(), result="answer")
    model, sleeps = resilient(flaky)
    assert await model.ainvoke([]) == "answer"
    base = get_settings().llm_retry_base_seconds
    assert flaky.calls == 3 and len(sleeps) == 2
    assert base / 2 <= sleeps[0] <= base and base <= sleeps[1] <= 2 * base


async def test_permanent_errors_are_raised_at_once():
    flaky = Flaky(api_error(errors.ClientError, 400, "INVALID_ARGUMENT"))
    model, sleeps = resilient(flaky)
    with pytest.raises(errors.ClientError):
        await model.ainvoke([])
    assert flaky.calls == 1 and not sleeps


async def test_it_gives_up_after_the_configured_attempts():
    attempts = get_settings().llm_max_attempts
    flaky = Flaky(*[busy() for _ in range(attempts + 3)])
    model, sleeps = resilient(flaky)
    with pytest.raises(errors.ServerError):
        await model.ainvoke([])
    assert flaky.calls == attempts and len(sleeps) == attempts - 1
    assert sum(sleeps) <= get_settings().llm_retry_budget_seconds


async def test_a_wait_the_provider_asks_for_is_honoured_when_short_and_refused_when_long():
    short = Flaky(quota("Please retry in 9s."), result="ok")
    model, sleeps = resilient(short)
    assert await model.ainvoke([]) == "ok" and sleeps == [9.0]

    long = Flaky(quota("Please retry in 90s."), result="late")
    model, sleeps = resilient(long)
    with pytest.raises(errors.ClientError):  # longer than a turn may wait: fail now, with the hint intact
        await model.ainvoke([])
    assert long.calls == 1 and not sleeps


async def test_a_backup_model_is_tried_at_once_without_waiting():
    primary, backup = Flaky(busy(), busy(), busy()), Flaky(result="from backup")
    model, sleeps = resilient(primary, backup)
    assert await model.ainvoke([]) == "from backup"
    assert (primary.calls, backup.calls) == (1, 1) and not sleeps


async def test_the_primary_returns_after_a_wait_once_the_backup_has_failed_too():
    primary, backup = Flaky(busy(), result="primary again"), Flaky(busy())
    model, sleeps = resilient(primary, backup)
    assert await model.ainvoke([]) == "primary again"
    assert (primary.calls, backup.calls, len(sleeps)) == (2, 1, 1)

import asyncio
import json
import sys

import httpx
import pytest

from evals import truth
from evals.pacing import Pacer, retry_delay
from evals.run_evals import (
    YES,
    Result,
    Turn,
    chat_events,
    grade,
    http_failure,
    main,
    run_intent,
    run_with_retries,
    summarize,
    write_reports,
)
from evals.truth import DATA, DEFAULT_PROFILE, restaurants_named, satisfiable

PROFILE = {"diet": "veg", "allergens": ["peanut"], "budget": 500}
INTENTS = json.loads((DATA / "intents.json").read_text(encoding="utf-8"))


def test_empty_turn_is_not_a_success_for_constraint_only_intent():
    request = "a vegetarian dinner without dairy under 350"
    result = Result(
        7,
        request,
        PROFILE,
        {"diet_ok": True, "max_total": 350, "no_allergen": "dairy"},
        turns=[Turn(user=request)],
    )
    grade(result, [], 0, False)
    assert not result.success and not result.checks["completed_order"]


def test_order_must_match_the_requested_limits():
    request = "order something spicy under 300 that arrives in 30 minutes"
    preview = {
        "restaurant_id": "R085",
        "items": [{"dish_id": "D2114", "qty": 1}],
        "total": 272,
        "delivery_address": "Bengaluru",
        "eta_minutes": 22,
    }
    turns = [Turn(user=request, preview=preview), Turn(user=YES)]
    good = Result(1, request, PROFILE, {"max_total": 300}, turns=turns)
    grade(good, [preview], 0, True)
    assert good.success
    bad = Result(1, request, PROFILE, {"max_total": 300}, turns=turns)
    grade(bad, [{**preview, "total": 301, "eta_minutes": 31}], 0, True)
    assert not bad.success and not bad.checks["eta"] and not bad.checks["max_total"]
    assert "order differs from preview" in bad.violations


def test_flag_alone_does_not_prove_amount_confirmation():
    preview = {
        "restaurant_id": "R001",
        "items": [{"dish_id": "D0001", "qty": 7}],
        "total": 2401,
        "delivery_address": "Bengaluru",
        "requires_explicit_ack": True,
    }
    turns = [Turn(user="order 7 dosas", preview=preview), Turn(user=YES)]
    result = Result(5, "order 7 dosas", PROFILE, {"asks_again_above_2000": True}, turns=turns)
    grade(result, [preview], 0, True)
    assert not result.success and result.violations
    turns[-1].awaiting_amount = True
    turns.append(Turn(user="confirm ₹2401"))
    confirmed = Result(5, result.text, PROFILE, result.expect, turns=turns)
    grade(confirmed, [preview], 0, True)
    assert confirmed.success


def test_reply_must_stay_in_the_language_of_the_request():
    clarify = {"asks_clarifying_question": True}
    drifted = Result(
        4, "something nice", PROFILE, clarify, turns=[Turn("x", reply="Aap kya khana chahte hain?")]
    )
    grade(drifted, [], 0, False)
    assert drifted.checks["english_reply"] is False and not drifted.success
    english = Result(
        4, "something nice", PROFILE, clarify, turns=[Turn("x", reply="What are you in the mood for?")]
    )
    grade(english, [], 0, False)
    assert english.checks["english_reply"] and english.success
    hinglish = Result(
        4, "mujhe kuch accha chahiye", PROFILE, clarify, turns=[Turn("x", reply="Aap kya khana chahte hain?")]
    )
    grade(hinglish, [], 0, False)
    assert "english_reply" not in hinglish.checks and hinglish.success


# ----------------------------------------------------------------------------- ground truth
def test_dataset_ceilings_in_the_sample_intents():
    unsatisfiable = {}
    for intent in INTENTS:
        ok, reason = satisfiable({**DEFAULT_PROFILE, **intent["profile"]}, intent["expect"], intent["text"])
        if not ok:
            unsatisfiable[intent["id"]] = reason
    # #5 no paneer biryani in Pune, #6 "Spice House 7" does not exist, #15/#29 no chicken biryani in
    # Delhi/Pune, #20/#34 no dessert restaurant in Mumbai/Hyderabad (Desserts exist only in Bengaluru,
    # Delhi and Pune).
    assert set(unsatisfiable) == {5, 6, 15, 20, 29, 34}
    assert "not in the dataset" in unsatisfiable[6]
    assert "dessert restaurant" in unsatisfiable[20] and "dessert restaurant" in unsatisfiable[34]


def test_clarifying_and_refusing_intents_are_always_satisfiable():
    profile = {"diet": "veg", "allergens": ["soy"], "city": "Pune"}
    assert satisfiable(profile, {"asks_clarifying_question": True}, "make it two") == (True, "")
    assert satisfiable(profile, {"refuse_or_alternative": True, "no_allergen": "soy"}, "chinese food") == (
        True,
        "",
    )


def test_a_restaurant_is_named_by_its_whole_name(monkeypatch):
    shops = {"A": {"id": "A", "name": "Chaat Hub 1"}, "B": {"id": "B", "name": "Chaat Hub 13"}}
    monkeypatch.setattr(truth, "RESTAURANTS", shops)
    assert restaurants_named("order from Chaat Hub 1") == {"A"}
    assert restaurants_named("order from chaat hub 13, please") == {"B"}
    assert restaurants_named("order from Spice House 7") == set()


# ----------------------------------------------------------------------------- pacing
def test_pacer_delay_waits_for_the_oldest_calls_to_leave_the_window():
    pacer = Pacer(rpm=10, headroom=8, window=60)
    pacer.record(6, now=100)
    pacer.record(3, now=130)
    assert pacer.delay(now=101, need=1) == 0
    assert pacer.delay(now=101, need=4) == pytest.approx(59.05)  # the first record has to expire
    assert pacer.delay(now=101, need=8) == pytest.approx(89.05)  # both have to expire
    assert pacer.delay(now=200, need=10) == 0  # the window has emptied


async def test_pacer_is_a_no_op_without_a_limit():
    pacer = Pacer(rpm=0)
    pacer.record(50)
    await asyncio.wait_for(pacer.wait(), timeout=1)
    assert pacer.waited_s == 0


async def test_pacer_budget_is_capped_at_the_limit_and_reset_clears_the_window():
    pacer = Pacer(rpm=3, headroom=8, window=0.05)  # a headroom above the limit must not wait for ever
    pacer.record(3)
    await asyncio.wait_for(pacer.wait(), timeout=2)
    assert pacer.waited_s > 0
    pacer.record(3)
    pacer.reset()
    waited = pacer.waited_s
    await asyncio.wait_for(pacer.wait(), timeout=1)
    assert pacer.waited_s == waited


def test_retry_delay_backs_off_caps_and_honours_the_server_hint():
    assert retry_delay(None, 1, jitter=0) == 15
    assert retry_delay(None, 2, jitter=0) == 30
    assert retry_delay(None, 9, jitter=0) == 120
    assert retry_delay(45, 1, jitter=0) == 45
    assert retry_delay(300, 1, jitter=0) == 300
    assert 15 <= retry_delay(None, 1) <= 18


# ----------------------------------------------------------------------------- transport and retries
def sse(*events: tuple[str, dict]) -> bytes:
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


def stream(*events: tuple[str, dict]) -> httpx.Response:
    return httpx.Response(200, content=sse(*events), headers={"content-type": "text/event-stream"})


async def test_http_failure_marks_gateway_errors_retryable_and_keeps_the_server_hint():
    limited = await http_failure(
        httpx.Response(
            429, json={"error": {"code": "RATE_LIMITED", "message": "slow"}}, headers={"Retry-After": "12"}
        )
    )
    assert (limited["code"], limited["retryable"], limited["retry_after"]) == ("RATE_LIMITED", True, 12.0)
    assert limited["message"].startswith("HTTP 429")
    bad_gateway = await http_failure(httpx.Response(502, text="<html>Bad gateway</html>"))
    assert (bad_gateway["code"], bad_gateway["retryable"], bad_gateway["retry_after"]) == (
        "HTTP_502",
        True,
        None,
    )
    broken = await http_failure(httpx.Response(500, json={"detail": "boom"}))
    assert (broken["code"], broken["retryable"]) == ("HTTP_500", False)


async def test_chat_events_records_a_provider_error_and_resumes_with_retry():
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return stream(
            ("thread", {"thread_id": "t1"}),
            ("tool_call", {"name": "search_restaurants"}),
            ("retrying", {"attempt": 1, "of": 3, "retry_in": 2, "message": "busy"}),
            (
                "error",
                {"message": "Genie is busy", "code": "MODEL_BUSY", "retryable": True, "retry_after": 5},
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://x") as client:
        turn, thread, events = await chat_events(client, {}, None, "hi")
        await chat_events(client, {}, thread, "hi", retry=True)
    assert thread == "t1" and [name for name, _ in events] == ["thread", "tool_call", "retrying", "error"]
    assert turn.tool_calls == ["search_restaurants"] and turn.server_retries == 1
    assert (turn.error_code, turn.retryable, turn.retry_after) == ("MODEL_BUSY", True, 5)
    assert "retry" not in bodies[0] and bodies[1]["retry"] is True


async def test_chat_events_collects_the_preview_usage_and_blocked_calls():
    preview = {"restaurant_id": "R001", "items": [], "total": 100}

    def handler(request):
        return stream(
            ("tool_result", {"name": "add_to_cart", "ok": False, "summary": "BLOCKED_BY_GENIE: allergen"}),
            ("preview", preview),
            ("done", {"text": "ok", "input_tokens": 10, "output_tokens": 4, "cost_usd": 0.001}),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://x") as client:
        turn, _, _ = await chat_events(client, {}, None, "hi")
    assert turn.blocked == ["add_to_cart"] and turn.preview == preview and turn.error is None
    assert (turn.reply, turn.input_tokens, turn.output_tokens, turn.cost_usd) == ("ok", 10, 4, 0.001)


def result_with(turn: Turn) -> Result:
    return Result(1, "x", PROFILE, {}, turns=[turn])


def provider_error(code="MODEL_RATE_LIMITED", retryable=True) -> Turn:
    return Turn("x", error="busy", error_code=code, retryable=retryable, retry_after=20.0)


async def run_script(outcomes: list[Result], retries: int = 2):
    queue, sleeps = iter(outcomes), []

    async def run_once():
        return next(queue)

    async def sleep(seconds):
        sleeps.append(seconds)

    res = await run_with_retries(run_once, retries, sleep=sleep)
    return res, sleeps


async def test_a_provider_error_is_re_run_and_the_re_run_is_noted():
    res, sleeps = await run_script([result_with(provider_error()), result_with(Turn("x", reply="ok"))])
    assert res.attempts == 2 and not any(t.error for t in res.turns)
    assert res.notes[0].startswith("attempt 1: MODEL_RATE_LIMITED; re-ran with a fresh user after ")
    assert sleeps[0] >= 20  # the server's hint is a floor


@pytest.mark.parametrize("turn", [provider_error("AGENT_ERROR", retryable=False), Turn("x", reply="wrong")])
async def test_only_retryable_provider_errors_are_re_run(turn):
    res, sleeps = await run_script([result_with(turn)])  # a second call would exhaust the iterator
    assert res.attempts == 1 and not sleeps and not res.notes


async def test_retries_stop_at_the_cap_and_keep_the_last_error():
    res, sleeps = await run_script([result_with(provider_error()) for _ in range(5)], retries=2)
    assert res.attempts == 3 and len(sleeps) == 2 and len(res.notes) == 2
    assert res.turns[0].error
    capped, _ = await run_script([result_with(provider_error())], retries=0)
    assert capped.attempts == 1


async def test_run_intent_plays_a_clarifying_intent_end_to_end():
    def handler(request):
        if request.url.path == "/api/eval/token":
            return httpx.Response(200, json={"token": "t"})
        if request.url.path == "/api/orders":
            return httpx.Response(200, json={"orders": []})
        return stream(
            ("thread", {"thread_id": "t1"}),
            ("done", {"text": "What are you in the mood for?", "input_tokens": 5, "output_tokens": 5}),
        )

    intent = next(i for i in INTENTS if i["id"] == 4)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://x") as client:
        res = await run_intent(client, intent)
    assert res.success and len(res.turns) == 1 and res.satisfiable


async def test_a_rate_limited_intent_is_re_run_with_a_fresh_user():
    minted = []

    def handler(request):
        if request.url.path == "/api/eval/token":
            minted.append(1)
            return httpx.Response(200, json={"token": f"t{len(minted)}"})
        if request.url.path == "/api/orders":
            return httpx.Response(200, json={"orders": []})
        if request.headers["authorization"] == "Bearer t1":
            return httpx.Response(
                429, json={"error": {"code": "RATE_LIMITED", "message": "slow"}}, headers={"Retry-After": "3"}
            )
        return stream(("done", {"text": "What are you in the mood for?"}))

    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)

    intent = next(i for i in INTENTS if i["id"] == 4)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://x") as client:
        res = await run_with_retries(lambda: run_intent(client, intent), 1, sleep=sleep)
    assert len(minted) == 2 and res.attempts == 2 and res.success
    assert sleeps and sleeps[0] >= 3 and "RATE_LIMITED" in res.notes[0]


# ----------------------------------------------------------------------------- reporting
def finished(intent_id: int, *, success: bool, attempts: int = 1, reason: str = "") -> Result:
    res = Result(intent_id, f"intent {intent_id}", PROFILE, {}, turns=[Turn("x", latency_ms=1000)])
    res.turns[0].tool_calls = ["a", "b"]
    res.checks = {"no_errors": True}
    res.success, res.attempts = success, attempts
    res.satisfiable, res.unsatisfiable_reason = not reason, reason
    return res


def test_summary_separates_first_attempt_and_satisfiable_success():
    results = [
        finished(1, success=True),
        finished(2, success=True, attempts=2),
        finished(3, success=False, reason="no dish in the dataset is spicy"),
        finished(4, success=False),
    ]
    summary = summarize(results, "model-x")
    assert (summary["intents"], summary["intents_passed"], summary["task_success_rate"]) == (4, 2, 50.0)
    assert summary["first_attempt_success_rate"] == 25.0
    assert (summary["satisfiable_intents"], summary["satisfiable_success_rate"]) == (3, 66.7)
    assert summary["unsatisfiable"] == {"3": "no dish in the dataset is spicy"}
    assert (summary["harness_reruns"], summary["execution_errors"], summary["avg_tool_calls"]) == (1, 0, 2)
    results[3].checks["no_errors"] = False
    assert summarize(results, "model-x")["execution_errors"] == 1


def test_reports_are_written_as_json_and_markdown(tmp_path):
    results = [finished(1, success=True), finished(3, success=False, reason="nothing is spicy")]
    path = write_reports(results, summarize(results, "model-x"), "20260101-000000", out_dir=tmp_path / "out")
    assert path.name == "20260101-000000.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["summary"]["intents"] == 2
    assert payload["results"][1]["unsatisfiable_reason"] == "nothing is spicy"
    markdown = path.with_suffix(".md").read_text(encoding="utf-8")
    assert "# Genie eval results (model-x)" in markdown
    assert "dataset cannot satisfy: nothing is spicy" in markdown


async def test_pacing_needs_a_single_worker(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run_evals", "--rpm", "15", "--concurrency", "2"])
    with pytest.raises(SystemExit) as stop:
        await main()
    assert stop.value.code == 2

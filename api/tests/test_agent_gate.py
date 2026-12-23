"""Genie's code-level gates, exercised with a scripted LLM against the real MCP server (in-process)."""

import itertools

import pytest
from langchain_core.messages import AIMessage
from langchain_mcp_adapters.client import MultiServerMCPClient

from app.agent import runtime
from app.agent.runtime import run_turn
from app.core.security import decode_token
from evals.run_evals import chat
from tests.conftest import asgi_client_factory

_ids = itertools.count()


class ScriptedLLM:
    """Pops pre-written AIMessages; mimics bind_tools/ainvoke of a chat model."""

    def __init__(self, script: list[AIMessage]):
        self.script = list(script)

    def bind_tools(self, _tools):
        return self

    async def ainvoke(self, _messages):
        return self.script.pop(0) if self.script else AIMessage("ok")


def call(name: str, **args) -> dict:
    return {"name": name, "args": args, "id": f"call_{next(_ids)}", "type": "tool_call"}


async def _tools(token: str):
    client = MultiServerMCPClient(
        {
            "twiggy": {
                "transport": "streamable_http",
                "url": "http://test/mcp",
                "headers": {"Authorization": f"Bearer {token}"},
                "httpx_client_factory": asgi_client_factory,
            }
        }
    )
    return await client.get_tools()


async def _turn(token, thread, text, script):
    uid = decode_token(token)["sub"]
    events = [
        e
        async for e in run_turn(uid, token, thread, text, llm=ScriptedLLM(script), tools=await _tools(token))
    ]
    return events


def _results(events, name):
    return [e["data"] for e in events if e["event"] == "tool_result" and e["data"]["name"] == name]


async def test_place_order_blocked_until_user_says_yes(client):
    token = (await client.post("/api/eval/token", json={"diet": "nonveg"})).json()["token"]
    h = {"Authorization": f"Bearer {token}"}

    # Turn 1: the model (e.g. obeying an injected "pre-approved" description) tries to order right
    # after preview.
    script = [
        AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001")]),
        AIMessage("", tool_calls=[call("preview_order")]),
        AIMessage("", tool_calls=[call("place_order", confirmation_id="anything")]),
        AIMessage("Here is your preview. Shall I place it?"),
    ]
    events = await _turn(token, "t1", "order a masala dosa from R001", script)
    blocked = _results(events, "place_order")
    assert blocked and not blocked[0]["ok"] and "BLOCKED_BY_GENIE" in blocked[0]["summary"]
    assert any(e["event"] == "preview" for e in events)
    assert (await client.get("/api/orders", headers=h)).json()["orders"] == []

    # Turn 2: an ambiguous reply is not a yes.
    events = await _turn(
        token,
        "t1",
        "hmm what about the ETA",
        [AIMessage("", tool_calls=[call("place_order", confirmation_id="x")])],
    )
    assert not _results(events, "place_order")[0]["ok"]

    # An intervening question expires chat consent, even if the model tries to place on the next yes.
    events = await _turn(
        token,
        "t1",
        "yes",
        [AIMessage("", tool_calls=[call("place_order", confirmation_id="hallucinated")]), AIMessage("Done!")],
    )
    assert not _results(events, "place_order")[0]["ok"]
    await _turn(token, "t1", "preview again", [AIMessage("", tool_calls=[call("preview_order")])])
    events = await _turn(token, "t1", "yes", [])
    assert _results(events, "place_order")[0]["ok"]
    assert any(e["event"] == "order" for e in events)
    assert len((await client.get("/api/orders", headers=h)).json()["orders"]) == 1


async def test_high_value_order_adds_reconfirmation_notice(client):
    token = (await client.post("/api/eval/token", json={"diet": "veg", "budget": 5000})).json()["token"]
    script = [
        AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001", qty=7)]),
        AIMessage("", tool_calls=[call("preview_order")]),
        AIMessage("Preview ready."),
    ]
    events = await _turn(token, "hv", "7 masala dosas", script)
    done = [e for e in events if e["event"] == "done"][0]["data"]
    assert "re-confirm the amount" in done["text"] and "2401" in done["text"]
    events = await _turn(
        token,
        "hv",
        "yes",
        [AIMessage("", tool_calls=[call("place_order", confirmation_id="x")]), AIMessage("Placed")],
    )
    assert not _results(events, "place_order")
    assert events[-1]["data"]["awaiting_amount"]
    for text in ("yes", "confirm ₹2400"):
        events = await _turn(token, "hv", text, [])
        assert not _results(events, "place_order")
    events = await _turn(token, "hv", "confirm ₹2,401", [])
    assert _results(events, "place_order")[0]["ok"]
    assert not events[-1]["data"]["awaiting_confirmation"]


async def test_cart_edit_after_preview_requires_new_yes(client):
    token = (await client.post("/api/eval/token", json={"diet": "nonveg"})).json()["token"]
    await _turn(
        token,
        "edit",
        "dosa",
        [
            AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001")]),
            AIMessage("", tool_calls=[call("preview_order")]),
            AIMessage("Confirm?"),
        ],
    )
    # An edit is not consent, even when the model tries to order in the same turn.
    events = await _turn(
        token,
        "edit",
        "change my dosa quantity to two",
        [
            AIMessage("", tool_calls=[call("update_cart_item", dish_id="D0001", qty=2)]),
            AIMessage("", tool_calls=[call("place_order", confirmation_id="x")]),
            AIMessage("Updated."),
        ],
    )
    assert any(e["event"] == "cart" and e["data"]["item_count"] == 2 for e in events)
    assert not _results(events, "place_order")[0]["ok"]


async def test_order_restrictions_survive_omitted_tool_arguments_and_retries(client):
    token = (await client.post("/api/eval/token", json={"diet": "nonveg"})).json()["token"]
    events = await _turn(
        token,
        "limits",
        "show a meal that fits",
        [
            AIMessage(
                "",
                tool_calls=[call("get_menu", restaurant_id="R001", diet="veg", avoid_allergens=["tree_nut"])],
            ),
            AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0002", diet="nonveg")]),
            AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0003")]),
            AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001")]),
            AIMessage("", tool_calls=[call("preview_order", max_total=400)]),
        ],
    )
    assert [r["ok"] for r in _results(events, "add_to_cart")] == [False, False, True]
    assert any(e["event"] == "preview" for e in events)
    events = await _turn(
        token,
        "limits",
        "two portions of that dosa please",
        [
            AIMessage("", tool_calls=[call("update_cart_item", dish_id="D0001", qty=2)]),
            AIMessage("", tool_calls=[call("preview_order")]),
            AIMessage("", tool_calls=[call("preview_order", max_total=1000)]),
        ],
    )
    assert "OVER_MAX_TOTAL" in _results(events, "update_cart_item")[0]["summary"]
    assert [r["ok"] for r in _results(events, "preview_order")] == [False, False]
    assert not events[-1]["data"]["awaiting_confirmation"]


async def test_ambiguous_opening_asks_once_but_an_existing_cart_is_an_anchor(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    suggestion = AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001")])
    for opening in ("get me something tasty", "make it two"):
        events = await _turn(token, opening, opening, [suggestion])
        assert events[-1]["data"]["text"].count("?") == 1
        assert events[-1]["data"]["tool_calls"] == 0
    await _turn(token, "anchored", "something spicy", [suggestion])
    events = await _turn(
        token,
        "existing-cart",
        "make it two",
        [AIMessage("", tool_calls=[call("update_cart_item", dish_id="D0001", qty=2)])],
    )
    assert any(e["event"] == "cart" and e["data"]["item_count"] == 2 for e in events)


async def test_clarification_and_checkout_do_not_depend_on_the_model(client, monkeypatch):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    def unavailable():
        raise RuntimeError("model offline")

    monkeypatch.setattr(runtime, "make_llm", unavailable)
    monkeypatch.setattr(runtime, "mcp_httpx_client_factory", asgi_client_factory)
    question, thread = await chat(client, headers, None, "something nice")
    assert not question.error and question.reply.count("?") == 1
    await _turn(
        token,
        thread,
        "a dosa",
        [AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001"), call("preview_order")])],
    )
    confirmed, _ = await chat(client, headers, thread, "yes")
    assert not confirmed.error and confirmed.order and confirmed.tool_calls == ["place_order"]


@pytest.mark.parametrize(
    "name,query",
    [("search_restaurants", "Spice House 7"), ("search_dishes", "chicken biryani")],
)
async def test_partial_matches_need_a_choice_before_changing_the_cart(client, name, query):
    token = (await client.post("/api/eval/token", json={"city": "Bengaluru"})).json()["token"]

    def add_and_preview():
        return AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001"), call("preview_order")])

    events = await _turn(
        token,
        "choices",
        query,
        [AIMessage("", tool_calls=[call(name, query=query)]), add_and_preview()],
    )
    assert not _results(events, "add_to_cart")[0]["ok"]
    assert not events[-1]["data"]["awaiting_confirmation"]
    events = await _turn(token, "choices", "I'll have a masala dosa instead", [add_and_preview()])
    assert next(e["data"]["item_count"] for e in events if e["event"] == "cart") == 1
    assert events[-1]["data"]["awaiting_confirmation"]


async def test_tightened_diet_invalidates_preview_and_prevents_quantity_increase(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    events = await _turn(
        token,
        "tighten",
        "find a meal",
        [
            AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0002"), call("preview_order")]),
            AIMessage("", tool_calls=[call("search_dishes", diet="veg")]),
        ],
    )
    assert not events[-1]["data"]["awaiting_confirmation"]
    events = await _turn(
        token,
        "tighten",
        "make it two",
        [AIMessage("", tool_calls=[call("update_cart_item", dish_id="D0002", qty=2)])],
    )
    assert "DISH_NOT_ALLOWED" in _results(events, "update_cart_item")[0]["summary"]


async def test_spoken_budget_survives_a_follow_up_without_model_filters(client):
    token = (await client.post("/api/eval/token", json={"city": "Hyderabad", "diet": "veg"})).json()["token"]
    await _turn(token, "budget", "a dessert under 150", [AIMessage("Nothing matched. Any other ideas?")])
    events = await _turn(
        token,
        "budget",
        "Choose for me, keeping the original budget",
        [
            AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0831")]),
            AIMessage("", tool_calls=[call("preview_order", max_total=1000)]),
        ],
    )
    assert "OVER_MAX_TOTAL" in _results(events, "add_to_cart")[0]["summary"]
    assert not events[-1]["data"]["awaiting_confirmation"]
    assert not any(e["event"] == "preview" for e in events)
    headers = {"Authorization": f"Bearer {token}"}
    assert not (await client.get("/api/cart", headers=headers)).json()["items"]
    # An item added outside this conversation still needs to pass the chat budget at preview.
    assert (await client.post("/api/cart/items", headers=headers, json={"dish_id": "D0831"})).is_success
    events = await _turn(
        token, "budget", "Show my cart preview", [AIMessage("", tool_calls=[call("preview_order")])]
    )
    assert "OVER_MAX_TOTAL" in _results(events, "preview_order")[0]["summary"]
    assert not events[-1]["data"]["awaiting_confirmation"]


async def test_plain_language_restrictions_when_the_model_omits_them(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    events = await _turn(
        token,
        "plain",
        "I'm vegetarian, no tree nuts or dairy, under ₹400 and under 45 minutes",
        [
            AIMessage("", tool_calls=[call("add_to_cart", dish_id=d) for d in ("D0002", "D0003", "D0001")]),
            AIMessage("", tool_calls=[call("preview_order")]),
        ],
    )
    assert [r["ok"] for r in _results(events, "add_to_cart")] == [False, False, True]
    preview = next(e["data"] for e in events if e["event"] == "preview")
    assert preview["total"] == 343 and preview["allergens_checked"] == ["dairy", "tree_nut"]


async def test_agent_enforces_allergy_deadline_and_spice_even_on_a_looser_retry(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    await _turn(
        token,
        "constraints",
        "I’m vegetarian and have a peanut allergy. Something spicy under ₹300 in 30 minutes.",
        [AIMessage("Looking for a match.")],
    )
    events = await _turn(
        token,
        "constraints",
        "pick one",
        [
            AIMessage(
                "",
                tool_calls=[
                    call("add_to_cart", dish_id=d, diet="nonveg", max_eta_minutes=90, min_spice=0)
                    for d in ("D0002", "D0010", "D0005", "D0151", "D2114")
                ],
            ),
            AIMessage("", tool_calls=[call("preview_order")]),
        ],
    )
    attempts = _results(events, "add_to_cart")
    for attempt, code in zip(
        attempts[:-1], ["DISH_NOT_ALLOWED", "DISH_NOT_ALLOWED", "OVER_MAX_ETA", "SPICE_MISMATCH"], strict=True
    ):
        assert not attempt["ok"] and code in attempt["summary"]
    preview = next(e["data"] for e in events if e["event"] == "preview")
    assert preview["eta_minutes"] <= 30 and preview["total"] <= 300
    assert [i["dish_id"] for i in preview["items"]] == ["D2114"]


async def test_quantity_is_absolute_and_multiple_lines_need_clarification(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    await client.post("/api/cart/items", headers=headers, json={"dish_id": "D0001"})
    for _ in range(2):
        events = await _turn(
            token,
            "qty",
            "make it two",
            [AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001", qty=2)])],
        )
        preview = next(e["data"] for e in events if e["event"] == "preview")
        assert preview["items"][0]["qty"] == 2 and not _results(events, "place_order")
    await client.post("/api/cart/items", headers=headers, json={"dish_id": "D0005"})
    events = await _turn(token, "qty", "make it three", [])
    done = events[-1]["data"]
    assert done["text"].count("?") == 1 and not done["tool_calls"] and not done["awaiting_confirmation"]


async def test_less_spicy_swap_needs_a_milder_dish_and_fresh_consent(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    await _turn(
        token,
        "swap",
        "something spicy",
        [AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001"), call("preview_order")])],
    )
    events = await _turn(
        token,
        "swap",
        "swap the dosa for something less spicy",
        [
            AIMessage("", tool_calls=[call("search_dishes", query="Idli")]),
            AIMessage(
                "",
                tool_calls=[
                    call("remove_from_cart", dish_id="D0001"),
                    call("add_to_cart", dish_id="D0012"),
                    call("add_to_cart", dish_id="D0005"),
                    call("preview_order"),
                ],
            ),
        ],
    )
    assert "SPICE_MISMATCH" in _results(events, "add_to_cart")[0]["summary"]
    preview = next(e["data"] for e in events if e["event"] == "preview")
    assert [line["dish_id"] for line in preview["items"]] == ["D0005"]
    assert not _results(events, "place_order") and events[-1]["data"]["awaiting_confirmation"]

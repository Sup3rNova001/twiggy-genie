"""Genie's code-level gates, exercised with a scripted LLM against the real MCP server (in-process)."""

import itertools

import pytest
from google.genai import errors
from langchain_core.messages import AIMessage
from langchain_mcp_adapters.client import MultiServerMCPClient

from app.agent import runtime
from app.agent.graph import NO_DATA_REPLY, NO_PREVIEW_REPLY, NOTHING_TO_CONFIRM, graph
from app.agent.runtime import run_turn
from app.core.config import get_settings
from app.core.security import decode_token
from evals.run_evals import chat, chat_events
from tests.conftest import asgi_client_factory

_ids = itertools.count()


class ScriptedLLM:
    """Pops pre-written AIMessages (or raises scripted exceptions); stands in for a chat model."""

    def __init__(self, script: list[AIMessage | Exception]):
        self.script = list(script)

    def bind_tools(self, _tools):
        return self

    async def ainvoke(self, _messages):
        step = self.script.pop(0) if self.script else AIMessage("ok")
        if isinstance(step, Exception):
            raise step
        return step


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


async def _turn(token, thread, text, script, resume=False):
    uid = decode_token(token)["sub"]
    events = [
        e
        async for e in run_turn(
            uid, token, thread, text, llm=ScriptedLLM(script), tools=await _tools(token), resume=resume
        )
    ]
    return events


async def test_shared_order_from_chat_history_requires_the_hosts_yes(client, make_user, monkeypatch):
    host = await make_user()
    friend = await make_user(diet="veg")
    model = ScriptedLLM([AIMessage("", tool_calls=[call("create_group_order", restaurant_id="R001")])])
    monkeypatch.setattr(runtime, "make_llm", lambda model_name=None: model)
    monkeypatch.setattr(runtime, "mcp_httpx_client_factory", asgi_client_factory)

    turn, thread, events = await chat_events(client, host, None, "Start a group order for R001")
    assert not turn.error
    group = next(data for event, data in events if event == "group")
    assert group["is_host"] and group["share_url"].endswith(f"/group/{group['share_code']}")
    group_path = f"/api/groups/{group['share_code']}"
    item = await client.post(f"{group_path}/items", json={"dish_id": "D0001"}, headers=friend)
    assert item.status_code == 200 and item.json()["items"][0]["is_mine"]
    assert (await client.post(f"{group_path}/preview", headers=friend)).status_code == 404

    model.script.extend(
        [
            AIMessage("", tool_calls=[call("preview_group_order", share_code=group["share_code"])]),
            AIMessage("Review the shared order."),
        ]
    )
    turn, _ = await chat(client, host, thread, "Preview the group order")
    assert not turn.error
    assert (await client.get("/api/orders", headers=host)).json()["orders"] == []
    path = f"/api/chats/{thread}"
    saved = (await client.get(path, headers=host)).json()
    assert [message["role"] for message in saved["messages"]] == ["user", "assistant"] * 2
    assert turn.preview is not None
    assert saved["confirmation_id"] == turn.preview["confirmation_id"]
    assert (await client.get(path, headers=friend)).status_code == 404
    assert (await client.patch(path, json={"title": "Dinner with friends"}, headers=host)).status_code == 200
    assert (await client.get("/api/chats", headers=host)).json()[0]["title"] == "Dinner with friends"

    assert (
        await client.post(f"{group_path}/items", json={"dish_id": "D0001"}, headers=friend)
    ).status_code == 200
    renewed, _ = await chat(client, host, thread, "yes")
    assert not renewed.order and renewed.preview is not None
    assert renewed.preview["confirmation_id"] != saved["confirmation_id"]

    placed, _ = await chat(client, host, thread, "yes")
    assert placed.order and placed.tool_calls == ["place_order"]
    assert (await client.get(group_path, headers=friend)).json()["status"] == "ORDERED"
    assert (await client.get(path, headers=host)).json()["confirmation_id"] is None
    assert (await client.delete(path, headers=host)).status_code == 204
    assert (await client.get(path, headers=host)).status_code == 404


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

    # An intervening question expires chat consent. A bare yes with nothing to confirm never reaches the
    # model, so nothing it says or tries can place an order.
    events = await _turn(
        token,
        "t1",
        "yes",
        [AIMessage("", tool_calls=[call("place_order", confirmation_id="hallucinated")]), AIMessage("Done!")],
    )
    assert not _results(events, "place_order")
    assert events[-1]["data"]["text"] == NOTHING_TO_CONFIRM and events[-1]["data"]["tool_calls"] == 0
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
        "show a meal that fits within ₹400",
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


@pytest.mark.parametrize(
    "message",
    [
        "I'm hungry",
        "surprise me",
        "what's good?",
        "kuch khilao",
        "bhookh lagi hai",
        "feed me",
        "suggest something",
        "what should I eat today",
        "kya khaun",
        "recommend something please",
    ],
)
async def test_vague_openings_get_one_category_question_and_no_invented_options(client, message):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    invented = AIMessage("How about Paradise Biryani at ₹450?")
    events = await _turn(token, f"vague-{message}", message, [invented])
    done = events[-1]["data"]
    assert done["tool_calls"] == 0 and done["text"].count("?") == 1
    assert "₹" not in done["text"] and "Paradise" not in done["text"]


async def test_prices_quoted_before_any_search_are_replaced(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    events = await _turn(
        token, "invented", "recommend a good biryani place", [AIMessage("Try Paradise Biryani, only ₹450!")]
    )
    assert events[-1]["data"]["text"] == NO_DATA_REPLY
    assert [e["data"]["text"] for e in events if e["event"] == "replace"] == [NO_DATA_REPLY]
    # a limit the user stated, or one in the profile, is not an invention
    events = await _turn(
        token,
        "grounded",
        "something light under ₹300",
        [AIMessage("Sure, I'll keep it under ₹300. Any cuisine in mind?")],
    )
    assert "₹300" in events[-1]["data"]["text"] and not any(e["event"] == "replace" for e in events)
    # a vague message later in a thread is answered with the category question, in the user's language
    await _turn(token, "mid", "hello", [AIMessage("Hi! What would you like to eat?")])
    events = await _turn(token, "mid", "kuch khilao", [AIMessage("Try the Paradise Biryani, ₹450!")])
    assert events[-1]["data"]["text"].startswith("Abhi kya mood hai")


async def test_a_cap_only_the_model_supplied_is_not_remembered(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    events = await _turn(
        token,
        "invented-cap",
        "two masala dosas",
        [
            # the model mistakes the quantity for a spending limit
            AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001", qty=2, max_total=2)]),
            AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001", qty=2)]),
            AIMessage("Added."),
        ],
    )
    first, second = _results(events, "add_to_cart")
    assert "OVER_MAX_TOTAL" in first["summary"] and second["ok"]


async def test_a_confirmation_question_without_a_preview_forces_one(client):
    token = (await client.post("/api/eval/token", json={"diet": "nonveg"})).json()["token"]
    events = await _turn(
        token,
        "phantom",
        "a masala dosa from R001",
        [
            AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001")]),
            AIMessage("Added the dosa. Shall I place this order? (yes/no)"),
            AIMessage("Here is your preview. Shall I place this order? (yes/no)"),
        ],
    )
    assert [e["data"]["text"] for e in events if e["event"] == "replace"] == [""]
    assert len(_results(events, "preview_order")) == 1 and any(e["event"] == "preview" for e in events)
    assert events[-1]["data"]["awaiting_confirmation"]
    events = await _turn(token, "phantom", "yes", [])
    assert any(e["event"] == "order" for e in events)


async def test_a_second_unbacked_confirmation_question_is_replaced_not_looped(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    events = await _turn(
        token,
        "phantom2",
        "a masala dosa",
        [AIMessage("Shall I place the order for you?"), AIMessage("Should I place the order now?")],
    )
    done = events[-1]["data"]
    assert len(_results(events, "preview_order")) == 1 and not _results(events, "place_order")
    assert done["text"] == NO_PREVIEW_REPLY and not done["awaiting_confirmation"]


async def test_a_bare_yes_reaches_the_model_only_when_it_answers_a_question(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    trap = AIMessage("", tool_calls=[call("place_order", confirmation_id="made-up")])
    events = await _turn(token, "bare", "yes", [trap, AIMessage("Placed!")])
    assert events[-1]["data"]["text"] == NOTHING_TO_CONFIRM and not _results(events, "place_order")
    await _turn(token, "bare-q", "something spicy", [AIMessage("Would you like it mild or fiery?")])
    events = await _turn(token, "bare-q", "yes", [AIMessage("Fiery it is.")])
    assert events[-1]["data"]["text"] == "Fiery it is."


async def test_a_named_closed_restaurant_is_reported_closed_not_missing(client):
    token = (await client.post("/api/eval/token", json={"diet": "nonveg", "city": "Bengaluru"})).json()[
        "token"
    ]
    headers = {"Authorization": f"Bearer {token}"}
    dish_id = (await client.get("/api/restaurants/R013/menu", headers=headers)).json()["dishes"][0]["dish_id"]
    search = AIMessage("", tool_calls=[call("search_restaurants", query="Spice Junction 13")])
    events = await _turn(
        token,
        "closed",
        "order something from Spice Junction 13",
        [
            search,
            AIMessage("", tool_calls=[call("add_to_cart", dish_id=dish_id)]),
            AIMessage("Sorry, I couldn't find that restaurant."),
        ],
    )
    (found,) = _results(events, "search_restaurants")
    assert found["summary"].startswith("CLOSED_NOW: Spice Junction 13.")
    assert not _results(events, "add_to_cart")[0]["ok"]
    assert (await client.get("/api/cart", headers=headers)).json()["items"] == []
    assert events[-1]["data"]["text"].endswith("Spice Junction 13 is closed right now.")
    # code adds the fact only when the model has not already said it
    said = AIMessage("Spice Junction 13 is closed right now. Want something similar that is open?")
    events = await _turn(token, "closed-2", "order something from Spice Junction 13", [search, said])
    assert events[-1]["data"]["text"].count("closed right now") == 1


async def _place_dosa(token: str, thread: str) -> str:
    await _turn(
        token,
        thread,
        "a masala dosa from R001",
        [
            AIMessage("", tool_calls=[call("add_to_cart", dish_id="D0001"), call("preview_order")]),
            AIMessage("Preview ready. Shall I place this order?"),
        ],
    )
    events = await _turn(token, thread, "yes", [])
    return next(e["data"]["order_id"] for e in events if e["event"] == "order")


async def test_cancelling_needs_a_yes_to_the_exact_order(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "sim_speed", 1.0)  # keep the order cancellable while the test runs
    token = (await client.post("/api/eval/token", json={"diet": "nonveg"})).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    order_id = await _place_dosa(token, "cx")

    async def status() -> str:
        return (await client.get(f"/api/orders/{order_id}", headers=headers)).json()["status"]

    # The model asks to cancel; code asks the user and cancels nothing. A preview in the same turn
    # is refused, because one yes can authorise only one action.
    events = await _turn(
        token,
        "cx",
        "cancel my order",
        [
            AIMessage("", tool_calls=[call("cancel_order", order_id=order_id), call("preview_order")]),
            AIMessage("Please confirm."),
        ],
    )
    done = events[-1]["data"]
    assert [r["ok"] for r in _results(events, "cancel_order")] == [False]
    assert not _results(events, "preview_order")[0]["ok"] and not done["awaiting_confirmation"]
    assert done["awaiting_cancel"] and f"Cancel order {order_id} from " in done["text"]
    assert done["text"].endswith("Reply yes to cancel it, or no to keep it.")
    assert await status() != "CANCELLED"

    # Their yes cancels exactly that order, whatever the model would have done.
    other = AIMessage("", tool_calls=[call("cancel_order", order_id="ORD-00000000")])
    events = await _turn(token, "cx", "yes, cancel it", [other])
    assert [r["ok"] for r in _results(events, "cancel_order")] == [True]
    done = events[-1]["data"]
    assert done["tool_calls"] == 1 and f"Order {order_id} is cancelled" in done["text"]
    assert await status() == "CANCELLED"


async def test_declining_or_changing_the_subject_drops_a_pending_cancellation(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "sim_speed", 1.0)
    token = (await client.post("/api/eval/token", json={"diet": "nonveg"})).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    order_id = await _place_dosa(token, "keep")
    ask = [AIMessage("", tool_calls=[call("cancel_order", order_id=order_id)]), AIMessage("Please confirm.")]
    assert (await _turn(token, "keep", "cancel it", ask))[-1]["data"]["awaiting_cancel"]
    events = await _turn(token, "keep", "no, keep it", [AIMessage("Okay, it stays.")])
    assert not events[-1]["data"]["awaiting_cancel"]
    events = await _turn(token, "keep", "yes", [])
    assert not _results(events, "cancel_order") and events[-1]["data"]["text"] == NOTHING_TO_CONFIRM
    assert (await client.get(f"/api/orders/{order_id}", headers=headers)).json()["status"] != "CANCELLED"
    # a typed exact id is explicit consent and still works directly
    typed = [AIMessage("", tool_calls=[call("cancel_order", order_id=order_id)]), AIMessage("Done.")]
    events = await _turn(token, "keep", f"cancel {order_id}", typed)
    assert [r["ok"] for r in _results(events, "cancel_order")] == [True]


async def test_cancelling_a_foreign_or_made_up_order_asks_nothing(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "sim_speed", 1.0)
    owner = (await client.post("/api/eval/token", json={"diet": "nonveg"})).json()["token"]
    stranger = (await client.post("/api/eval/token", json={})).json()["token"]
    order_id = await _place_dosa(owner, "own")
    for bogus in (order_id, "ORD-DEADBEEF", "my last one"):
        script = [AIMessage("", tool_calls=[call("cancel_order", order_id=bogus)]), AIMessage("Not found.")]
        events = await _turn(stranger, "bogus", "cancel my order", script)
        assert not _results(events, "cancel_order")[0]["ok"] and not events[-1]["data"]["awaiting_cancel"]
    headers = {"Authorization": f"Bearer {owner}"}
    assert (await client.get(f"/api/orders/{order_id}", headers=headers)).json()["status"] != "CANCELLED"


def _busy():
    return errors.ServerError(
        503,
        {
            "error": {
                "code": 503,
                "message": "This model is experiencing high demand.",
                "status": "UNAVAILABLE",
            }
        },
    )


async def test_a_busy_model_is_retried_and_the_user_only_sees_the_answer(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_retry_base_seconds", 0.0)
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    events = await _turn(token, "busy", "find me a masala dosa", [_busy(), _busy(), AIMessage("Found one.")])
    names = [e["event"] for e in events]
    assert "error" not in names and names.count("retrying") == 2
    assert [e["data"]["attempt"] for e in events if e["event"] == "retrying"] == [2, 3]
    assert events[-1]["event"] == "done" and events[-1]["data"]["text"] == "Found one."


async def test_after_an_outage_try_again_resumes_the_same_turn_without_repeating_the_message(
    client, monkeypatch
):
    monkeypatch.setattr(get_settings(), "llm_retry_base_seconds", 0.0)
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    outage = [_busy() for _ in range(get_settings().llm_max_attempts)]
    failed = (await _turn(token, "outage", "find me a masala dosa", outage))[-1]
    assert (
        failed["event"] == "error" and failed["data"]["code"] == "MODEL_BUSY" and failed["data"]["retryable"]
    )
    assert not any(leak in failed["data"]["message"] for leak in ("503", "demand", "UNAVAILABLE"))

    resumed = await _turn(token, "outage", "find me a masala dosa", [AIMessage("Here you go.")], resume=True)
    assert resumed[-1]["event"] == "done" and resumed[-1]["data"]["text"] == "Here you go."
    config = {"configurable": {"thread_id": f"{decode_token(token)['sub']}:outage"}}
    state = await graph.aget_state(config)
    assert [type(m).__name__ for m in state.values["messages"]] == ["HumanMessage", "AIMessage"]
    assert not state.next


async def test_try_again_after_a_completed_turn_starts_a_new_one(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    await _turn(token, "done", "find me a masala dosa", [AIMessage("First answer.")])
    again = await _turn(token, "done", "find me a masala dosa", [AIMessage("Second answer.")], resume=True)
    assert again[-1]["data"]["text"] == "Second answer."
    config = {"configurable": {"thread_id": f"{decode_token(token)['sub']}:done"}}
    assert len((await graph.aget_state(config)).values["messages"]) == 4


async def test_a_new_message_after_an_outage_is_answered_not_blocked_by_the_failed_turn(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "llm_retry_base_seconds", 0.0)
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    outage = [_busy() for _ in range(get_settings().llm_max_attempts)]
    assert (await _turn(token, "moved-on", "find me a masala dosa", outage))[-1]["event"] == "error"
    events = await _turn(token, "moved-on", "actually, something else", [AIMessage("Sure, something else.")])
    assert events[-1]["event"] == "done" and events[-1]["data"]["text"] == "Sure, something else."
    config = {"configurable": {"thread_id": f"{decode_token(token)['sub']}:moved-on"}}
    state = await graph.aget_state(config)
    assert state.values["messages"][-2].content == "actually, something else" and not state.next


async def test_errors_a_retry_cannot_fix_are_not_retried_and_do_not_leak(client):
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    script = [ValueError("bad tool schema for add_to_cart"), AIMessage("never reached")]
    events = await _turn(token, "broken", "find me a masala dosa", script)
    assert [e["event"] for e in events if e["event"] in ("retrying", "error")] == ["error"]
    error = events[-1]["data"]
    assert error["code"] == "AGENT_ERROR" and not error["retryable"] and "schema" not in error["message"]


async def test_the_backup_model_answers_when_the_primary_keeps_failing(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "gemini_fallback_model", "backup-model")
    models = {None: ScriptedLLM([_busy()]), "backup-model": ScriptedLLM([AIMessage("From the backup.")])}
    monkeypatch.setattr(runtime, "make_llm", lambda model=None: models[model])
    token = (await client.post("/api/eval/token", json={})).json()["token"]
    uid = decode_token(token)["sub"]
    events = [
        e async for e in run_turn(uid, token, "backup", "find me a masala dosa", tools=await _tools(token))
    ]
    assert events[-1]["data"]["text"] == "From the backup."
    assert any(e["event"] == "retrying" and "backup" in e["data"]["message"] for e in events)

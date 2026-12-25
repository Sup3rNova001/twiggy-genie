"""Contract tests: the eight required MCP tools and POST /api/eval/token must stay exactly as the brief says.

tests/contract/required_tools.json pins names, argument schemas, annotations and output fields. After a
deliberate, reviewed contract change regenerate it with:  UPDATE_CONTRACT=1 pytest tests/test_contract.py
"""

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from mcp import ClientSession
from sqlalchemy import update

from app.core.db import SessionLocal
from app.mcp.contract import describe_tool, diff_contract
from app.mcp.server import REQUIRED_TOOLS
from app.models import OrderConfirmation
from tests.conftest import asgi_client_factory, mcp_session, mint_token

SNAPSHOT = Path(__file__).parent / "contract" / "required_tools.json"


@pytest.fixture(scope="module")
async def live_tools(ready_app):
    async with asgi_client_factory() as client:
        token = await mint_token(client)
    async with mcp_session(token) as (read, write, *_), ClientSession(read, write) as session:
        await session.initialize()
        return {t.name: t for t in (await session.list_tools()).tools}


async def test_required_tools_match_the_pinned_snapshot(live_tools):
    current = {name: describe_tool(live_tools[name]) for name in sorted(REQUIRED_TOOLS)}
    if os.environ.get("UPDATE_CONTRACT"):
        SNAPSHOT.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    assert set(expected) == set(REQUIRED_TOOLS)
    assert diff_contract(expected, current) == []


def test_no_required_tool_asks_for_new_mandatory_arguments():
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
    mandatory = {name: spec["input"]["required"] for name, spec in expected.items()}
    assert mandatory["place_order"] == ["confirmation_id"]
    assert mandatory["get_menu"] == ["restaurant_id"]
    assert mandatory["add_to_cart"] == ["dish_id"]
    assert mandatory["track_order"] == mandatory["cancel_order"] == ["order_id"]
    assert all(not mandatory[name] for name in ("search_restaurants", "view_cart", "preview_order"))


def test_diff_flags_renames_new_required_args_and_dropped_output_fields():
    base = {
        "t": {
            "annotations": {"readOnlyHint": True},
            "input": {"required": [], "properties": {"q": {"type": "string"}}},
            "output": {"a": "string", "b": "integer"},
        }
    }
    assert diff_contract(base, base) == []
    grown = json.loads(json.dumps(base))
    grown["t"]["output"]["extra"] = "string"
    assert diff_contract(base, grown) == []
    required = json.loads(json.dumps(base))
    required["t"]["input"]["required"] = ["q"]
    assert "input schema changed" in diff_contract(base, required)[0]
    dropped = json.loads(json.dumps(base))
    del dropped["t"]["output"]["b"]
    assert "output field b" in diff_contract(base, dropped)[0]
    assert diff_contract(base, {}) == ["t: tool is missing"]


def test_confirmation_rule_is_part_of_the_tool_descriptions(live_tools):
    assert "confirmation_id" in live_tools["preview_order"].description
    assert "confirmation_id" in live_tools["place_order"].description


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
async def test_eval_token_is_a_working_mcp_bearer_for_every_diet(client, diet):
    body = {"diet": diet, "allergens": ["peanut"], "city": "Pune", "budget": 300}
    r = await client.post("/api/eval/token", json=body)
    assert r.status_code == 200 and set(r.json()) == {"token"} and isinstance(r.json()["token"], str)
    async with mcp_session(r.json()["token"]) as (read, write, *_), ClientSession(read, write) as session:
        await session.initialize()
        profile = (await session.call_tool("get_profile", {})).structuredContent
    assert (profile["diet"], profile["allergens"], profile["city"], profile["default_budget"]) == (
        diet,
        ["peanut"],
        "Pune",
        300,
    )


async def test_eval_token_accepts_an_empty_profile(client):
    r = await client.post("/api/eval/token", json={})
    assert r.status_code == 200 and set(r.json()) == {"token"}


@pytest.mark.parametrize(
    "body,expected",
    [
        ({"allergens": ["fish"]}, ("nonveg", ["fish"], 1000)),
        ({"allergens": ["Sesame", "mustard"]}, ("nonveg", ["mustard", "sesame"], 1000)),
        ({"allergens": ["None"]}, ("nonveg", [], 1000)),
        ({"allergens": [""]}, ("nonveg", [], 1000)),
        ({"allergens": None, "diet": None, "budget": None, "city": None}, ("nonveg", [], 1000)),
        ({"allergens": "peanut, dairy"}, ("nonveg", ["dairy", "peanut"], 1000)),
        (
            {"allergens": ["Peanuts", "tree nuts", "gluten-free"]},
            ("nonveg", ["gluten", "peanut", "tree_nut"], 1000),
        ),
        ({"diet": "Vegetarian", "budget": "₹750"}, ("veg", [], 750)),
        ({"diet": "non-veg", "budget": 20}, ("nonveg", [], 50)),
        ({"budget": 500.0, "city": "bangalore"}, ("nonveg", [], 500)),
    ],
)
async def test_eval_token_tolerates_sloppy_profiles(client, body, expected):
    r = await client.post("/api/eval/token", json=body)
    assert r.status_code == 200 and set(r.json()) == {"token"}
    headers = {"Authorization": f"Bearer {r.json()['token']}"}
    profile = (await client.get("/api/profile", headers=headers)).json()
    assert (profile["diet"], profile["allergens"], profile["default_budget"]) == expected


@pytest.mark.parametrize("body", [{"city": "Atlantis"}, {"diet": "carnivore"}, {"budget": "lots"}])
async def test_eval_token_still_rejects_what_it_cannot_honour(client, body):
    assert (await client.post("/api/eval/token", json=body)).status_code == 422


async def test_place_order_refuses_an_expired_confirmation_over_mcp(client):
    async with mcp_session(await mint_token(client)) as (read, write, *_), ClientSession(read, write) as s:
        await s.initialize()
        await s.call_tool("add_to_cart", {"dish_id": "D0001"})
        cid = (await s.call_tool("preview_order", {})).structuredContent["confirmation_id"]
        async with SessionLocal() as db:
            await db.execute(
                update(OrderConfirmation)
                .where(OrderConfirmation.id == cid)
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
            )
            await db.commit()
        result = await s.call_tool("place_order", {"confirmation_id": cid})
    assert result.isError and "CONFIRMATION_EXPIRED" in result.content[0].text

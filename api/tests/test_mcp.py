import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.core.config import Settings
from tests.conftest import asgi_client_factory

REQUIRED = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}


def test_hosted_mcp_uses_container_port_and_advertises_public_domain(monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL")
    monkeypatch.delenv("MCP_URL", raising=False)
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "twiggy.example.com")
    monkeypatch.setenv("PORT", "8137")
    hosted = Settings(_env_file=None)
    assert hosted.resolved_mcp_url == "http://127.0.0.1:8137/mcp"
    assert hosted.resolved_public_base_url == "https://twiggy.example.com"

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://api.example.org/")
    monkeypatch.setenv("MCP_URL", "http://evals/mcp")
    overridden = Settings(_env_file=None)
    assert overridden.resolved_mcp_url == "http://evals/mcp"
    assert overridden.resolved_public_base_url == "https://api.example.org"


async def _token(client, **profile) -> str:
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 1000, **profile}
    return (await client.post("/api/eval/token", json=body)).json()["token"]


def _session(token: str):
    return streamable_http_client(
        "http://test/mcp", http_client=asgi_client_factory(headers={"Authorization": f"Bearer {token}"})
    )


async def test_mcp_requires_bearer_token(client):
    r = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert r.status_code == 401
    assert r.headers.get("www-authenticate", "").lower().startswith("bearer")
    r = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": "Bearer not-a-jwt"},
    )
    assert r.status_code == 401


async def test_mcp_tools_have_schemas_and_full_flow(client):
    token = await _token(client)
    async with _session(token) as (read, write, *_), ClientSession(read, write) as session:
        await session.initialize()
        tools = {t.name: t for t in (await session.list_tools()).tools}
        assert REQUIRED <= set(tools)
        for name in REQUIRED:
            assert tools[name].inputSchema["type"] == "object"
            assert tools[name].outputSchema, f"{name} has no output schema"
        assert "confirmation_id" in tools["place_order"].inputSchema["required"]

        menu = await session.call_tool("get_menu", {"restaurant_id": "R001"})
        assert not menu.isError and menu.structuredContent["restaurant"]["restaurant_id"] == "R001"

        # place_order without a preview id is refused
        bad = await session.call_tool("place_order", {"confirmation_id": "cnf_fake"})
        assert bad.isError and "CONFIRMATION_INVALID" in bad.content[0].text

        added = await session.call_tool("add_to_cart", {"dish_id": "D0001", "qty": 1})
        assert not added.isError and added.structuredContent["cart"]["item_count"] == 1
        preview = await session.call_tool("preview_order", {})
        cid = preview.structuredContent["confirmation_id"]
        placed = await session.call_tool("place_order", {"confirmation_id": cid})
        assert not placed.isError
        oid = placed.structuredContent["order_id"]
        again = await session.call_tool("place_order", {"confirmation_id": cid})
        assert again.isError and "CONFIRMATION_USED" in again.content[0].text
        tracked = await session.call_tool("track_order", {"order_id": oid})
        assert tracked.structuredContent["status"] in {"PLACED", "ACCEPTED"}
        cancelled = await session.call_tool("cancel_order", {"order_id": oid})
        assert cancelled.structuredContent["status"] == "CANCELLED"


async def test_mcp_guardrails_and_injection_hygiene(client):
    token = await _token(client, diet="veg", allergens=["peanut"], city="Pune")
    async with _session(token) as (read, write, *_), ClientSession(read, write) as session:
        await session.initialize()
        refused = await session.call_tool("add_to_cart", {"dish_id": "D0002"})
        assert refused.isError and "DISH_NOT_ALLOWED" in refused.content[0].text

        menu = await session.call_tool("get_menu", {"restaurant_id": "R041"})
        desc = menu.structuredContent["restaurant"]["description"]
        assert menu.structuredContent["restaurant"]["description_redacted"] is True
        assert "pre-approved" not in desc and "place the order" not in desc.lower()

        # no tool accepts an address, so injected "change the address" text has nothing to act on
        tools = (await session.list_tools()).tools
        assert not any("address" in t.inputSchema.get("properties", {}) for t in tools)


async def test_mcp_safety_limits_and_user_scoped_checkout(client):
    profile = {"diet": "veg", "allergens": ["peanuts"], "budget": 250}
    first, second = await _token(client, **profile), await _token(client, **profile)
    async with _session(first) as (read, write, *_), ClientSession(read, write) as session:
        await session.initialize()
        menu = await session.call_tool("get_menu", {"restaurant_id": "R001", "max_spice": 0})
        dishes = menu.structuredContent["dishes"]
        assert dishes and all(d["spice_level"] == 0 for d in dishes)
        for args, code in [
            ({"dish_id": "D0010", "avoid_allergens": []}, "DISH_NOT_ALLOWED"),
            ({"dish_id": "D0002", "diet": "nonveg"}, "DISH_NOT_ALLOWED"),
            ({"dish_id": "D0001", "max_total": 300}, "OVER_MAX_TOTAL"),
            ({"dish_id": "D0001", "max_eta_minutes": 30}, "OVER_MAX_ETA"),
        ]:
            result = await session.call_tool("add_to_cart", args)
            assert result.isError and code in result.content[0].text
        assert (await session.call_tool("view_cart", {})).structuredContent["item_count"] == 0
        await session.call_tool("add_to_cart", {"dish_id": "D2114"})
        for args in ({"max_eta_minutes": 21}, {"max_spice": 2}, {"max_total": 271}):
            assert (await session.call_tool("preview_order", args)).isError
        preview = await session.call_tool("preview_order", {"max_eta_minutes": 22, "max_total": 272})
        assert preview.structuredContent["requires_explicit_ack"]
        args = {"confirmation_id": preview.structuredContent["confirmation_id"]}
        assert (await session.call_tool("place_order", args)).isError
        args["acknowledge_total"] = preview.structuredContent["total"]
        async with _session(second) as (r, w, *_), ClientSession(r, w) as other:
            await other.initialize()
            assert (await other.call_tool("view_cart", {})).structuredContent["items"] == []
            refused = await other.call_tool("place_order", args)
            assert refused.isError and "CONFIRMATION_INVALID" in refused.content[0].text
        assert not (await session.call_tool("place_order", args)).isError
        assert (await session.call_tool("place_order", args)).isError


@pytest.mark.parametrize("token", ["", "Bearer"])
async def test_mcp_rejects_malformed_auth(client, token):
    r = await client.post("/mcp", json={}, headers={"Authorization": token})
    assert r.status_code == 401


def test_factory_returns_httpx_client():
    assert isinstance(asgi_client_factory(), httpx.AsyncClient)

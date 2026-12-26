import httpx
import pytest
from mcp import ClientSession

from app.core.config import Settings
from app.mcp.arguments import unknown_argument_error
from tests.conftest import asgi_client_factory, mcp_session, mint_token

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


def test_same_origin_ui_overrides_a_stale_separate_web_origin(monkeypatch, tmp_path):
    monkeypatch.delenv("PUBLIC_BASE_URL")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", "twiggy.example.com")
    monkeypatch.setenv("WEB_BASE_URL", "https://old-frontend.vercel.app")
    assert Settings(_env_file=None).resolved_web_base_url == "https://old-frontend.vercel.app"

    (tmp_path / "index.html").write_text("<!doctype html>")
    monkeypatch.setenv("WEB_DIST", str(tmp_path))
    assert Settings(_env_file=None).resolved_web_base_url == "https://twiggy.example.com"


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
    token = await mint_token(client)
    async with mcp_session(token) as (read, write, *_), ClientSession(read, write) as session:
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
    token = await mint_token(client, diet="veg", allergens=["peanut"], city="Pune")
    async with mcp_session(token) as (read, write, *_), ClientSession(read, write) as session:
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
    first, second = await mint_token(client, **profile), await mint_token(client, **profile)
    async with mcp_session(first) as (read, write, *_), ClientSession(read, write) as session:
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
        async with mcp_session(second) as (r, w, *_), ClientSession(r, w) as other:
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


async def test_mcp_rejects_unknown_arguments_instead_of_dropping_them(client):
    async with mcp_session(await mint_token(client)) as (read, write, *_), ClientSession(read, write) as s:
        await s.initialize()
        bad = await s.call_tool("add_to_cart", {"dish_id": "D0001", "quantity": 3})
        assert bad.isError and "UNKNOWN_ARGUMENT" in bad.content[0].text
        assert "did you mean 'qty'" in bad.content[0].text
        assert (await s.call_tool("view_cart", {})).structuredContent["item_count"] == 0
        good = await s.call_tool("add_to_cart", {"dish_id": "D0001", "qty": 3})
        assert good.structuredContent["cart"]["items"][0]["qty"] == 3
        assert (await s.call_tool("view_cart", {"restaurant_id": "R001"})).isError


def test_unknown_argument_hints():
    schema = {"properties": {"dish_id": {}, "qty": {}, "max_total": {}, "max_eta_minutes": {}}}
    msg = unknown_argument_error("add_to_cart", {"dish_idd": "D1", "budget": 300, "zzz": 1, "qty": 2}, schema)
    assert "'dish_idd' (did you mean 'dish_id'?)" in msg and "'budget' (did you mean 'max_total'?)" in msg
    assert "'zzz'." in msg and "'qty'" not in msg
    assert unknown_argument_error("add_to_cart", {"dish_id": "D1", "qty": 2}, schema) is None
    assert unknown_argument_error("view_cart", None, {"properties": {}}) is None
    assert "Valid arguments: none" in unknown_argument_error("view_cart", {"x": 1}, {})


def test_factory_returns_httpx_client():
    assert isinstance(asgi_client_factory(), httpx.AsyncClient)

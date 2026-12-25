"""Smoke checks for the demo account and bearer-token contract."""

from evals.edge.common import call, rpc
from evals.edge.server.helpers import rep, rest, tok_for


async def t_transport_auth(client):
    denied = await rpc(client, None, "tools/list")
    rep.check("transport_auth", "MCP requires a bearer token", denied.status == 401, denied.status)
    token = await tok_for(client)
    allowed = await rpc(client, token, "tools/list")
    rep.check(
        "transport_auth", "MCP accepts a test bearer token", allowed.status == 200 and not allowed.is_error
    )


async def t_rest_auth(client):
    denied = await rest(client, None, "GET", "/api/me")
    rep.check("rest_auth", "Profile requires a bearer", denied.status_code == 401, denied.status_code)
    token = await tok_for(client)
    allowed = await rest(client, token, "GET", "/api/me")
    rep.check("rest_auth", "Test bearer can read profile", allowed.status_code == 200, allowed.status_code)


async def t_eval_token(client):
    first = await tok_for(client, diet="jain", allergens=["peanut"], city="Pune", budget=500)
    second = await tok_for(client, diet="jain", allergens=["peanut"], city="Pune", budget=500)
    profile = (await call(client, first, "get_profile")).data or {}
    rep.check(
        "eval_token",
        "A minted bearer carries the submitted profile",
        (profile.get("diet"), profile.get("allergens"), profile.get("city"), profile.get("default_budget"))
        == ("jain", ["peanut"], "Pune", 500),
    )
    a = await rest(client, first, "GET", "/api/me")
    b = await rest(client, second, "GET", "/api/me")
    rep.check(
        "eval_token",
        "Minting the same profile produces two separate users",
        a.is_success and b.is_success and a.json()["id"] != b.json()["id"],
    )

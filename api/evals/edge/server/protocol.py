"""Server groups protocol, sdk_client and isolation: MCP conformance, the SDK client, per-user isolation."""

import json

import httpx
import jwt
from jsonschema import Draft202012Validator

from evals.edge import common
from evals.edge.common import call, mint, rpc
from evals.edge.server.helpers import rep, rest, tok_for


async def t_protocol(c):
    A = "mcp-protocol"
    tok = await mint(c, "nonveg", [], "Bengaluru", 5000)
    r = await rpc(
        c,
        tok,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "edge-suite", "version": "1.0"},
        },
    )
    res = r.result
    rep.check(
        A,
        "initialize returns serverInfo + tools capability",
        bool(res.get("serverInfo")) and "tools" in (res.get("capabilities") or {}),
        json.dumps(res)[:200],
    )
    rep.info(A, "serverInfo / protocolVersion", f"{res.get('serverInfo')} / {res.get('protocolVersion')}")
    r = await rpc(c, tok, "ping")
    rep.check(A, "ping answered", r.status == 200 and not r.rpc_error, r.raw[:100])
    lt = await rpc(c, tok, "tools/list")
    tools = {t["name"]: t for t in lt.result.get("tools", [])}
    required = [
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    ]
    rep.check(
        A,
        "all 8 required tools are exposed",
        all(t in tools for t in required),
        [t for t in required if t not in tools],
    )
    rep.check(
        A,
        "every tool has inputSchema + outputSchema",
        all(t.get("inputSchema") and t.get("outputSchema") for t in tools.values()),
        [n for n, t in tools.items() if not (t.get("inputSchema") and t.get("outputSchema"))],
    )
    rep.check(
        A,
        "every tool has a description",
        all((t.get("description") or "").strip() for t in tools.values()),
        "",
    )
    rep.check(
        A,
        "place_order requires confirmation_id in its input schema",
        "confirmation_id" in tools["place_order"]["inputSchema"].get("required", []),
        "",
    )
    rep.check(
        A,
        "destructive tools are annotated (place_order, cancel_order destructiveHint)",
        all(
            (tools[n].get("annotations") or {}).get("destructiveHint")
            for n in ("place_order", "cancel_order")
        ),
        "",
    )
    rep.check(
        A,
        "read-only tools are annotated readOnlyHint",
        all(
            (tools[n].get("annotations") or {}).get("readOnlyHint")
            for n in ("search_restaurants", "get_menu", "view_cart", "track_order")
        ),
        "",
    )
    # structuredContent really matches outputSchema (typed outputs are truthful)
    ok_all, bad = True, []

    async def validate(name, **args):
        nonlocal ok_all
        rr = await call(c, tok, name, **args)
        if rr.is_error:
            bad.append(f"{name}: error {rr.text[:80]}")
            ok_all = False
            return rr
        errs = list(Draft202012Validator(tools[name]["outputSchema"]).iter_errors(rr.structured))
        if errs:
            ok_all = False
            bad.append(f"{name}: {errs[0].message[:100]}")
        return rr

    await validate("search_restaurants", query="dosa", limit=3)
    await validate("search_dishes", query="paneer", limit=3)
    await validate("get_menu", restaurant_id="R001")
    await validate("get_profile")
    await validate("view_cart")
    await validate("add_to_cart", dish_id="D0001", qty=1)
    p = await validate("preview_order")
    po = await validate("place_order", confirmation_id=(p.structured or {}).get("confirmation_id", "x"))
    oid = (po.structured or {}).get("order_id", "x")
    await validate("track_order", order_id=oid)
    await validate("list_orders")
    await validate("get_usual_order")
    await validate("cancel_order", order_id=oid)
    rep.check(A, "structuredContent validates against outputSchema for 12 tool calls", ok_all, bad)
    r = await call(c, tok, "add_to_cart", dish_id="D0001", qty="two")
    rep.check(
        A, "wrong arg type (qty='two') -> tool error, no crash", r.is_error and r.status == 200, r.text[:100]
    )
    r = await rpc(c, tok, "tools/call", {"name": "nonexistent_tool", "arguments": {}})
    rep.check(A, "unknown tool -> error result", r.is_error, r.text[:100])
    r = await c.post(
        "/mcp",
        content=b"{not json",
        headers={
            "Authorization": f"Bearer {tok}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    rep.check(
        A,
        "malformed JSON body -> 4xx (no 5xx)",
        400 <= r.status_code < 500 or (r.status_code == 200 and "error" in r.text),
        f"{r.status_code} {r.text[:100]}",
    )
    r = await c.get("/mcp", headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"})
    rep.info(A, "GET /mcp (non-SSE)", f"HTTP {r.status_code}")


async def t_sdk_client(c):
    A = "mcp-client"
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    tok = await mint(c, "veg", ["peanut"], "Bengaluru", 500)
    try:
        async with httpx.AsyncClient(
            headers={"Authorization": f"Bearer {tok}"}, follow_redirects=True, timeout=60
        ) as hc:
            async with streamable_http_client(f"{common.settings['base_url']}/mcp", http_client=hc) as (
                read,
                write,
                _,
            ):
                async with ClientSession(read, write) as s:
                    init = await s.initialize()
                    tl = await s.list_tools()
                    sr = await s.call_tool("search_restaurants", {"query": "dosa", "limit": 3})
                    gm = await s.call_tool("get_menu", {"restaurant_id": "R001"})
                    rep.check(
                        A,
                        "official MCP Python SDK client: initialize + list_tools",
                        init.serverInfo is not None and len(tl.tools) >= 8,
                        f"{init.serverInfo.name if init.serverInfo else None}, {len(tl.tools)} tools",
                    )
                    rep.check(
                        A,
                        "official SDK client: call_tool returns structuredContent "
                        "for search_restaurants and get_menu",
                        bool(sr.structuredContent) and bool(gm.structuredContent) and not sr.isError,
                        "",
                    )
                    bad = await s.call_tool("add_to_cart", {"dish_id": "D9999"})
                    rep.check(
                        A,
                        "official SDK client: domain error surfaces as isError result "
                        "(not a transport failure)",
                        bad.isError is True,
                        "",
                    )
    except Exception as e:
        rep.check(A, "official MCP Python SDK client round trip", False, repr(e)[:300])


async def t_isolation(c):
    A = "isolation"
    ta = await tok_for(c)
    tb = await tok_for(c)
    await call(c, ta, "add_to_cart", dish_id="D0001", qty=1)
    p1 = await call(c, ta, "preview_order")
    o1 = await call(c, ta, "place_order", confirmation_id=p1.structured["confirmation_id"])
    oid = (o1.structured or {}).get("order_id")
    rep.check(A, "setup: user A placed an order", bool(oid), o1.text[:150])
    r = await call(c, tb, "track_order", order_id=oid)
    rep.check(
        A,
        "user B cannot track user A's order (ORDER_NOT_FOUND)",
        r.is_error and r.code == "ORDER_NOT_FOUND",
        r.text[:120],
    )
    r = await call(c, tb, "cancel_order", order_id=oid)
    rep.check(
        A, "user B cannot cancel user A's order", r.is_error and r.code == "ORDER_NOT_FOUND", r.text[:120]
    )
    ta_track = await call(c, ta, "track_order", order_id=oid)
    rep.check(
        A,
        "A's order is untouched by B's cancel attempt",
        (ta_track.structured or {}).get("status") in ("PLACED", "ACCEPTED", "PREPARING"),
        (ta_track.structured or {}).get("status"),
    )
    lb = await call(c, tb, "list_orders")
    rep.check(A, "user B's list_orders does not include A's order", oid not in json.dumps(lb.structured), "")
    # confirmation ids are bound to the user that previewed
    await call(c, ta, "add_to_cart", dish_id="D0001", qty=1, replace_cart=True)
    p2 = await call(c, ta, "preview_order")
    cid = p2.structured["confirmation_id"]
    await call(c, tb, "add_to_cart", dish_id="D0001", qty=1)
    r = await call(c, tb, "place_order", confirmation_id=cid)
    rep.check(
        A,
        "user B cannot place an order with A's confirmation id",
        r.is_error and r.code == "CONFIRMATION_INVALID",
        r.text[:120],
    )
    lb = await call(c, tb, "list_orders")
    rep.check(A, "...and B has no orders afterwards", not (lb.structured or {}).get("orders"), "")
    r = await call(c, ta, "place_order", confirmation_id=cid)
    rep.check(A, "A's confirmation id was not burned by B's attempt", not r.is_error, r.text[:120])
    oid2 = (r.structured or {}).get("order_id")
    # tool args cannot impersonate another user
    victim = await tok_for(c)
    await call(c, victim, "clear_cart")
    attacker = await tok_for(c)
    await call(c, victim, "get_profile")
    sub_v = jwt.decode(victim, options={"verify_signature": False}, audience="twiggy")["sub"]
    r = await call(c, attacker, "add_to_cart", dish_id="D0001", qty=2, user_id=sub_v, userId=sub_v)
    vc = await call(c, victim, "view_cart")
    rep.check(
        A,
        "extra user_id arg cannot write into another user's cart",
        not (vc.structured or {}).get("items"),
        vc.text[:150],
    )
    # REST
    r = await rest(c, tb, "GET", f"/api/orders/{oid}")
    rep.check(A, "REST: user B GET /api/orders/{A's order} -> 404", r.status_code == 404, r.status_code)
    r = await rest(c, tb, "POST", f"/api/orders/{oid}/cancel")
    rep.check(A, "REST: user B cancel A's order -> 404", r.status_code == 404, r.status_code)
    r = await rest(c, tb, "GET", f"/api/orders/{oid}/events")
    rep.check(A, "REST SSE: user B cannot stream A's order events (404)", r.status_code == 404, r.status_code)
    r = await rest(c, tb, "GET", "/api/orders")
    rep.check(
        A,
        "REST: user B's /api/orders is empty",
        r.status_code == 200 and not r.json().get("orders"),
        r.text[:100],
    )
    for t, o in ((ta, oid), (ta, oid2)):
        if o:
            await call(c, t, "cancel_order", order_id=o)

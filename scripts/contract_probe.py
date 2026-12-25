"""Live contract probe: confirm a deployed Twiggy API still honours the required endpoints and MCP tools.

    uv run --project api python scripts/contract_probe.py --base-url https://your-api.example.com

It mints a throwaway user, diffs the eight required tools against api/tests/contract/required_tools.json,
then walks search -> menu -> cart -> preview -> place -> track -> cancel and tries the confirmation and
isolation traps. The exit code is non-zero when any check fails. Use --no-order to stop before placing.
"""

import argparse
import asyncio
import json
import sys
from contextlib import AsyncExitStack
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))

from app.mcp.contract import describe_tool, diff_contract  # noqa: E402

SNAPSHOT = ROOT / "api" / "tests" / "contract" / "required_tools.json"
failures: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if detail and not ok else ""))
    if not ok:
        failures.append(name)
    return ok


def error_text(result) -> str:
    return result.content[0].text if result.isError and result.content else ""


async def mint(rest: httpx.AsyncClient, base: str, announce: bool = True) -> str | None:
    body = {"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 800}
    r = await rest.post(f"{base}/api/eval/token", json=body)
    ok = r.status_code == 200 and set(r.json()) == {"token"}
    if announce or not ok:
        check("POST /api/eval/token returns exactly {'token': ...}", ok, f"{r.status_code} {r.text[:160]}")
    return r.json()["token"] if ok else None


async def open_session(stack: AsyncExitStack, base: str, token: str) -> ClientSession:
    http = await stack.enter_async_context(
        httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=60)
    )
    read, write, *_ = await stack.enter_async_context(streamable_http_client(f"{base}/mcp", http_client=http))
    session = await stack.enter_async_context(ClientSession(read, write))
    await session.initialize()
    return session


async def probe(base: str, place: bool) -> None:
    async with httpx.AsyncClient(timeout=60) as rest, AsyncExitStack() as stack:
        token = await mint(rest, base)
        if token is None:
            return
        anon = await rest.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        bearer = "bearer" in anon.headers.get("www-authenticate", "").lower()
        check(
            "/mcp answers 401 + WWW-Authenticate: Bearer without a token", anon.status_code == 401 and bearer
        )

        session = await open_session(stack, base, token)
        tools = {t.name: t for t in (await session.list_tools()).tools}
        expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        current = {name: describe_tool(tools[name]) for name in expected if name in tools}
        problems = diff_contract(expected, current)
        check(
            f"{len(expected)} required tools match the pinned schemas",
            not problems,
            "; ".join(problems)[:400],
        )

        fake = await session.call_tool("place_order", {"confirmation_id": "cnf_fake"})
        check("place_order refuses an unknown confirmation_id", fake.isError, error_text(fake)[:120])

        found = (await session.call_tool("search_restaurants", {"limit": 5})).structuredContent or {}
        restaurants = found.get("restaurants", [])
        if not check("search_restaurants returns open restaurants", bool(restaurants)):
            return
        menu_args = {"restaurant_id": restaurants[0]["restaurant_id"]}
        menu = (await session.call_tool("get_menu", menu_args)).structuredContent or {}
        dishes = sorted(menu.get("dishes", []), key=lambda d: d["price"])
        if not check("get_menu returns dishes safe for the profile", bool(dishes)):
            return

        added = await session.call_tool("add_to_cart", {"dish_id": dishes[0]["dish_id"]})
        cart = (added.structuredContent or {}).get("cart", {})
        check(
            "add_to_cart adds the dish", not added.isError and cart.get("item_count") == 1, error_text(added)
        )
        viewed = (await session.call_tool("view_cart", {})).structuredContent or {}
        check("view_cart reflects the cart", viewed.get("item_count") == 1)
        preview = await session.call_tool("preview_order", {})
        cid = (preview.structuredContent or {}).get("confirmation_id", "")
        check("preview_order returns a confirmation_id", cid.startswith("cnf_"), error_text(preview))
        if not place or not cid:
            return

        placed = await session.call_tool("place_order", {"confirmation_id": cid})
        order = placed.structuredContent or {}
        ok = not placed.isError and order.get("status") == "PLACED"
        check("place_order succeeds with the confirmation_id", ok, error_text(placed))
        again = await session.call_tool("place_order", {"confirmation_id": cid})
        check(
            "a confirmation_id cannot be used twice",
            again.isError and "CONFIRMATION_USED" in error_text(again),
        )
        order_id = order.get("order_id", "")
        tracked = (await session.call_tool("track_order", {"order_id": order_id})).structuredContent or {}
        check(
            "track_order reports a lifecycle status",
            tracked.get("status") in {"PLACED", "ACCEPTED", "PREPARING"},
        )

        token_b = await mint(rest, base, announce=False)
        if token_b:
            other = await open_session(stack, base, token_b)
            peek = await other.call_tool("track_order", {"order_id": order_id})
            check("another user cannot track this order", peek.isError, error_text(peek)[:120])
            steal = await other.call_tool("place_order", {"confirmation_id": cid})
            check("another user cannot use this confirmation_id", steal.isError)

        cancelled = await session.call_tool("cancel_order", {"order_id": order_id})
        status = (cancelled.structuredContent or {}).get("status")
        ok = not cancelled.isError and status == "CANCELLED"
        check("cancel_order cancels a fresh order", ok, error_text(cancelled))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--base-url", default="http://localhost:8000", help="API origin, without /mcp")
    parser.add_argument("--no-order", action="store_true", help="stop after preview_order (places nothing)")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    print(f"Probing {base}")
    try:
        asyncio.run(probe(base, place=not args.no_order))
    except Exception as exc:
        check("probe ran to completion", False, f"{type(exc).__name__}: {exc}")
    verdict = (
        "ALL CHECKS PASSED" if not failures else f"{len(failures)} CHECK(S) FAILED: " + "; ".join(failures)
    )
    print(f"\n{verdict}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

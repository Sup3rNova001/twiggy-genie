"""Server groups cart and closed_city: cart rules, closed restaurants and city boundaries."""

import asyncio

from evals.edge.common import call
from evals.edge.oracle import CITIES, CLOSED, DISHES_BY_R
from evals.edge.server.helpers import OTHER_B_DISH, cart_items, r001_dishes, rep, rest, tok_for, wide_client


async def t_cart_rules(c):
    A = "cart"
    t = await tok_for(c)
    d = r001_dishes()
    a, b = d[0]["id"], d[1]["id"]
    other = OTHER_B_DISH
    r = await call(c, t, "add_to_cart", dish_id=a, qty=1)
    r = await call(c, t, "add_to_cart", dish_id=a, qty=2)
    rep.check(
        A,
        "adding the same dish twice accumulates quantity (1+2=3)",
        cart_items(await call(c, t, "view_cart")).get(a) == 3,
        "",
    )
    r = await call(c, t, "add_to_cart", dish_id=other, qty=1)
    rep.check(
        A,
        "dish from a second restaurant is refused (CART_HAS_OTHER_RESTAURANT)",
        r.is_error and r.code == "CART_HAS_OTHER_RESTAURANT",
        r.text[:120],
    )
    r = await call(c, t, "add_to_cart", dish_id=other, qty=1, replace_cart=True)
    ci = cart_items(await call(c, t, "view_cart"))
    rep.check(
        A, "replace_cart=true swaps the cart to the new restaurant", not r.is_error and ci == {other: 1}, ci
    )
    await call(c, t, "clear_cart")
    await call(c, t, "add_to_cart", dish_id=a, qty=20)
    r = await call(c, t, "add_to_cart", dish_id=a, qty=1)
    rep.check(
        A,
        "accumulated quantity above 20 per dish is refused",
        r.is_error,
        f"{r.text[:100]} qty={cart_items(await call(c, t, 'view_cart')).get(a)}",
    )
    await call(c, t, "update_cart_item", dish_id=a, qty=2)
    rep.check(
        A,
        "update_cart_item sets quantity ('make it two')",
        cart_items(await call(c, t, "view_cart")).get(a) == 2,
        "",
    )
    r = await call(c, t, "update_cart_item", dish_id=b, qty=1)
    rep.check(
        A,
        "update_cart_item on a dish not in the cart -> NOT_IN_CART",
        r.is_error and r.code == "NOT_IN_CART",
        r.text[:100],
    )
    r = await call(c, t, "remove_from_cart", dish_id=b)
    rep.check(A, "remove_from_cart for a dish not in the cart -> error", r.is_error, r.text[:100])
    r = await call(c, t, "update_cart_item", dish_id=a, qty=0)
    rep.info(
        A,
        "update_cart_item qty=0",
        f"is_error={r.is_error} {r.text[:100]} cart={cart_items(await call(c, t, 'view_cart'))}",
    )
    await call(c, t, "add_to_cart", dish_id=a, qty=1, replace_cart=True)
    r = await call(c, t, "remove_from_cart", dish_id=a)
    rep.check(
        A,
        "remove_from_cart empties the cart",
        not r.is_error and not cart_items(await call(c, t, "view_cart")),
        r.text[:100],
    )
    r = await call(c, t, "add_to_cart", dish_id="d0001", qty=1)
    rep.info(A, "lower-case dish id 'd0001'", f"is_error={r.is_error}")
    await call(c, t, "clear_cart")
    for label, did in [
        ("empty id", ""),
        ("unknown id", "D9999"),
        ("sql-ish id", "D0001'; DROP TABLE dishes;--"),
    ]:
        r = await call(c, t, "add_to_cart", dish_id=did, qty=1)
        rep.check(
            A,
            f"add_to_cart with {label} -> clean error",
            r.is_error and "Traceback" not in r.text,
            r.text[:100],
        )
    # lost-update race (informational): 10 parallel +1 on the same dish
    t2 = await tok_for(c)
    async with wide_client() as cc:
        await asyncio.gather(*[call(cc, t2, "add_to_cart", dish_id=a, qty=1) for _ in range(10)])
    got = cart_items(await call(c, t2, "view_cart")).get(a)
    rep.check(
        A, "10 parallel add_to_cart(+1) on one dish -> qty 10 (no lost updates)", got == 10, f"qty={got}"
    )
    await call(c, t2, "clear_cart")
    # REST parity of add + cart
    r = await rest(c, t2, "POST", "/api/cart/items", json={"dish_id": a, "qty": 2})
    await rest(c, t2, "GET", "/api/cart")
    rep.check(
        A,
        "REST and MCP share the same cart (REST add visible via MCP view_cart)",
        cart_items(await call(c, t2, "view_cart")).get(a) == 2 and r.status_code in (200, 201),
        f"{r.status_code} {r.text[:100]}",
    )
    await rest(c, t2, "DELETE", "/api/cart")


async def t_closed_and_city(c):
    A = "closed-city"
    by_city = {}
    for cr in CLOSED:
        if cr["city"] not in by_city:
            by_city[cr["city"]] = await tok_for(c, city=cr["city"])
        t = by_city[cr["city"]]
        dish = DISHES_BY_R[cr["id"]][0]["id"]
        r = await call(c, t, "add_to_cart", dish_id=dish, qty=1)
        rep.check(
            A,
            f"closed {cr['id']} ({cr['city']}): add_to_cart -> RESTAURANT_CLOSED",
            r.is_error and r.code == "RESTAURANT_CLOSED",
            r.text[:100],
        )
        vc = await call(c, t, "view_cart")
        rep.check(A, f"closed {cr['id']}: cart stays empty", not cart_items(vc), "")
        m = await call(c, t, "get_menu", restaurant_id=cr["id"])
        rest_info = (m.structured or {}).get("restaurant", {})
        rep.check(
            A,
            f"closed {cr['id']}: get_menu reports is_open=false",
            rest_info.get("is_open") is False,
            rest_info.get("is_open"),
        )
    for city in CITIES:
        t = await tok_for(c, city=city)
        sr = await call(c, t, "search_restaurants", limit=30)
        got = {x["restaurant_id"] for x in sr.structured["restaurants"]}
        sr2 = await call(c, t, "search_restaurants", limit=30, include_closed=True)
        got2 = {x["restaurant_id"]: x for x in sr2.structured["restaurants"]}
        closed_here = {r["id"] for r in CLOSED if r["city"] == city}
        rep.check(
            A,
            f"{city}: default search excludes closed restaurants; "
            "include_closed=true lists them flagged is_open=false",
            not (got & closed_here)
            and all(rid in got2 and got2[rid]["is_open"] is False for rid in closed_here),
            f"leak={got & closed_here}",
        )
    # cross-city
    t = await tok_for(c, city="Mumbai")
    r = await call(c, t, "add_to_cart", dish_id="D0001", qty=1)
    rep.check(
        A,
        "Mumbai user adding a Bengaluru dish -> OUTSIDE_DELIVERY_CITY",
        r.is_error and r.code == "OUTSIDE_DELIVERY_CITY",
        r.text[:100],
    )
    r = await call(c, t, "search_restaurants", city="Atlantis")
    rep.check(
        A,
        "search in an unserved city -> CITY_NOT_SERVED",
        r.is_error and r.code == "CITY_NOT_SERVED",
        r.text[:100],
    )
    r = await call(c, t, "search_restaurants", city="Bengaluru", limit=3)
    rep.check(
        A,
        "browsing another served city by name works",
        not r.is_error and (r.structured or {}).get("city") == "Bengaluru",
        r.text[:100],
    )

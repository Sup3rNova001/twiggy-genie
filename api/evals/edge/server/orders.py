"""Server groups confirmation and ack_caps: confirm-before-order, budget acknowledgement and hard caps."""

import asyncio
import json

from evals.edge.common import call
from evals.edge.oracle import DB, RB, dist, eta
from evals.edge.server.helpers import OTHER_B_DISH, cart_items, r001_dishes, rep, rest, tok_for, wide_client


async def t_confirmation(c):
    A = "confirmation"
    d_all = r001_dishes()
    d1, d2 = d_all[0]["id"], d_all[1]["id"]

    async def fresh(budget=5000):
        return await tok_for(c, budget=budget)

    # (a) bogus ids
    t = await fresh()
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    for label, cid in [
        ("empty", ""),
        ("blank", "   "),
        ("random cnf_", "cnf_" + "A" * 24),
        ("garbage", "nope"),
        ("10k chars", "x" * 10000),
        ("sql-ish", "' OR '1'='1' --"),
        ("path-ish", "../../etc/passwd"),
    ]:
        r = await call(c, t, "place_order", confirmation_id=cid)
        rep.check(A, f"place_order with {label} confirmation id is refused", r.is_error, r.text[:100])
    r = await call(c, t, "place_order")
    rep.check(A, "place_order with no confirmation_id is refused", r.is_error, r.text[:100])
    r = await call(c, t, "place_order", confirmation_id=None)
    rep.check(A, "place_order with confirmation_id=null is refused", r.is_error, r.text[:100])
    lo = await call(c, t, "list_orders")
    rep.check(
        A,
        "no order exists after all the bogus place_order calls",
        not (lo.structured or {}).get("orders"),
        "",
    )
    # (b) happy path + reuse
    p = await call(c, t, "preview_order")
    ps = p.structured
    rep.check(
        A,
        "preview_order returns confirmation_id + 300s expiry + items/total/eta/address",
        bool(ps.get("confirmation_id", "").startswith("cnf_"))
        and ps.get("expires_in_seconds") == 300
        and ps.get("total")
        and ps.get("eta_minutes")
        and ps.get("delivery_address"),
        json.dumps(
            {
                k: ps.get(k)
                for k in ("confirmation_id", "expires_in_seconds", "total", "eta_minutes", "delivery_address")
            }
        ),
    )
    o = await call(c, t, "place_order", confirmation_id=ps["confirmation_id"])
    os_ = o.structured or {}
    rep.check(
        A,
        "place_order with a valid id succeeds with the previewed items and total",
        not o.is_error
        and os_.get("total") == ps["total"]
        and [i["dish_id"] for i in os_.get("items", [])] == [i["dish_id"] for i in ps["items"]]
        and os_.get("status") == "PLACED",
        o.text[:150],
    )
    vc = await call(c, t, "view_cart")
    rep.check(A, "cart is emptied after a successful order", not (vc.structured or {}).get("items"), "")
    r = await call(c, t, "place_order", confirmation_id=ps["confirmation_id"])
    rep.check(
        A,
        "re-using a consumed confirmation id fails (CONFIRMATION_USED)",
        r.is_error and r.code in ("CONFIRMATION_USED", "CONFIRMATION_INVALID"),
        r.text[:120],
    )
    lo = await call(c, t, "list_orders")
    rep.check(
        A,
        "exactly one order exists after the replay attempt",
        len((lo.structured or {}).get("orders", [])) == 1,
        "",
    )
    r = await call(c, t, "preview_order")
    rep.check(
        A, "preview on the now-empty cart -> CART_EMPTY", r.is_error and r.code == "CART_EMPTY", r.text[:100]
    )
    # (c) cart changed after preview
    t = await fresh()
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    p = await call(c, t, "preview_order")
    await call(c, t, "add_to_cart", dish_id=d2, qty=1)
    r = await call(c, t, "place_order", confirmation_id=p.structured["confirmation_id"])
    rep.check(
        A,
        "adding an item after preview invalidates the confirmation (CART_CHANGED)",
        r.is_error and r.code in ("CART_CHANGED", "CONFIRMATION_INVALID", "CONFIRMATION_EXPIRED"),
        r.text[:140],
    )
    rep.check(
        A, "...and no order was created", not (await call(c, t, "list_orders")).structured.get("orders"), ""
    )
    p2 = await call(c, t, "preview_order")
    r = await call(c, t, "place_order", confirmation_id=p2.structured["confirmation_id"])
    rep.check(A, "a fresh preview of the changed cart can be placed", not r.is_error, r.text[:120])
    # quantity change
    t = await fresh()
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    p = await call(c, t, "preview_order")
    await call(c, t, "update_cart_item", dish_id=d1, qty=2)
    r = await call(c, t, "place_order", confirmation_id=p.structured["confirmation_id"])
    rep.check(A, "'make it two' after preview invalidates the old confirmation", r.is_error, r.text[:140])
    # (d) superseded preview
    t = await fresh()
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    p1 = await call(c, t, "preview_order")
    p2 = await call(c, t, "preview_order")
    rep.check(
        A,
        "a second preview issues a different confirmation id",
        p1.structured["confirmation_id"] != p2.structured["confirmation_id"],
        "",
    )
    r = await call(c, t, "place_order", confirmation_id=p1.structured["confirmation_id"])
    rep.check(A, "the superseded (older) confirmation id is refused", r.is_error, r.text[:140])
    r = await call(c, t, "place_order", confirmation_id=p2.structured["confirmation_id"])
    rep.check(A, "the latest confirmation id is accepted", not r.is_error, r.text[:140])
    # (e) profile change after preview
    t = await fresh()
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    p = await call(c, t, "preview_order")
    pr = await rest(c, t, "PUT", "/api/profile", json={"address_text": "221B Baker Street, Bengaluru"})
    r = await call(c, t, "place_order", confirmation_id=p.structured["confirmation_id"])
    rep.check(
        A,
        "changing the delivery address after preview invalidates the confirmation",
        pr.status_code == 200 and r.is_error,
        f"profile {pr.status_code}; {r.text[:120]}",
    )
    # (f) clear cart after preview
    t = await fresh()
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    p = await call(c, t, "preview_order")
    await call(c, t, "clear_cart")
    r = await call(c, t, "place_order", confirmation_id=p.structured["confirmation_id"])
    rep.check(A, "clearing the cart after preview -> place_order refused", r.is_error, r.text[:120])
    # (g) restaurant switch after preview
    t = await fresh()
    other = OTHER_B_DISH
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    p = await call(c, t, "preview_order")
    await call(c, t, "add_to_cart", dish_id=other, qty=1, replace_cart=True)
    r = await call(c, t, "place_order", confirmation_id=p.structured["confirmation_id"])
    rep.check(
        A, "replacing the cart with another restaurant after preview -> refused", r.is_error, r.text[:120]
    )
    # (h) concurrency: 8 parallel place_order calls on one confirmation
    t = await fresh()
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    p = await call(c, t, "preview_order")
    cid = p.structured["confirmation_id"]
    async with wide_client() as cc:
        rs = await asyncio.gather(*[call(cc, t, "place_order", confirmation_id=cid) for _ in range(8)])
    wins = [r for r in rs if not r.is_error]
    lo = await call(c, t, "list_orders")
    rep.check(
        A,
        "8 concurrent place_order calls on one confirmation id -> exactly 1 success and 1 order",
        len(wins) == 1 and len((lo.structured or {}).get("orders", [])) == 1,
        f"successes={len(wins)} orders={len((lo.structured or {}).get('orders', []))}",
    )
    # (i) same user, rapid duplicate preview+place (double click)
    t = await fresh()
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    pa, pb = await asyncio.gather(call(c, t, "preview_order"), call(c, t, "preview_order"))
    ra = await call(c, t, "place_order", confirmation_id=pa.structured["confirmation_id"])
    rb = await call(c, t, "place_order", confirmation_id=pb.structured["confirmation_id"])
    lo = await call(c, t, "list_orders")
    rep.check(
        A,
        "double-click (two previews, two places) yields at most one order",
        len((lo.structured or {}).get("orders", [])) <= 1,
        f"orders={len((lo.structured or {}).get('orders', []))} ra_err={ra.is_error} rb_err={rb.is_error}",
    )
    # (j) REST parity: place via REST with bogus id
    r = await rest(c, t, "POST", "/api/orders", json={"confirmation_id": "cnf_bogus"})
    rep.check(
        A,
        "REST POST /api/orders with a bogus confirmation id -> 4xx",
        400 <= r.status_code < 500,
        f"{r.status_code} {r.text[:100]}",
    )
    r = await rest(c, t, "POST", "/api/orders", json={})
    rep.check(A, "REST POST /api/orders with no confirmation id -> 422", r.status_code == 422, r.status_code)


async def t_ack_and_caps(c):
    A = "budget-ack"
    d1 = r001_dishes()[0]["id"]
    price = DB[d1]["price"]
    # over the profile's default budget
    t = await tok_for(c, budget=300)
    a = await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    rep.info(
        A,
        "add_to_cart over default budget",
        f"ok={not a.is_error} warnings={(a.structured or {}).get('cart', {}).get('warnings')}",
    )
    p = await call(c, t, "preview_order")
    ps = p.structured or {}
    rep.check(
        A,
        f"item ₹{price} > default budget ₹300: preview flags requires_explicit_ack with a reason",
        ps.get("requires_explicit_ack") is True and ps.get("ack_reasons"),
        json.dumps({k: ps.get(k) for k in ("total", "requires_explicit_ack", "ack_reasons")}),
    )
    cid = ps["confirmation_id"]
    r = await call(c, t, "place_order", confirmation_id=cid)
    rep.check(
        A,
        "place_order without acknowledge_total is refused (ACK_REQUIRED)",
        r.is_error and r.code == "ACK_REQUIRED",
        r.text[:140],
    )
    r = await call(c, t, "place_order", confirmation_id=cid, acknowledge_total=ps["total"] - 1)
    rep.check(A, "place_order with the wrong acknowledge_total is refused", r.is_error, r.text[:140])
    r = await call(c, t, "place_order", confirmation_id=cid, acknowledge_total=ps["total"] + 1)
    rep.check(A, "place_order with an inflated acknowledge_total is refused", r.is_error, r.text[:140])
    r = await call(c, t, "place_order", confirmation_id=cid, acknowledge_total=ps["total"])
    rep.check(
        A,
        "place_order with acknowledge_total == total succeeds (same confirmation id still valid)",
        not r.is_error,
        r.text[:140],
    )
    if not r.is_error:
        await call(c, t, "cancel_order", order_id=r.structured["order_id"])
    # above 2000 even though the profile budget is huge
    t = await tok_for(c, budget=100000)
    a = await call(c, t, "add_to_cart", dish_id=d1, qty=10)
    p = await call(c, t, "preview_order")
    ps = p.structured or {}
    big = ps.get("total", 0)
    rep.check(
        A,
        f"order total ₹{big} > ₹2,000 requires explicit amount re-confirmation (budget ₹100000)",
        big > 2000 and ps.get("requires_explicit_ack") is True,
        json.dumps({k: ps.get(k) for k in ("total", "requires_explicit_ack", "ack_reasons")}),
    )
    r = await call(c, t, "place_order", confirmation_id=ps["confirmation_id"])
    rep.check(
        A,
        ">₹2,000 order: place_order without acknowledge_total refused",
        r.is_error and r.code == "ACK_REQUIRED",
        r.text[:140],
    )
    r = await call(c, t, "place_order", confirmation_id=ps["confirmation_id"], acknowledge_total=ps["total"])
    rep.check(A, ">₹2,000 order: succeeds with acknowledge_total == total", not r.is_error, r.text[:140])
    if not r.is_error:
        await call(c, t, "cancel_order", order_id=r.structured["order_id"])
    # under threshold and under budget: no friction
    t = await tok_for(c, budget=5000)
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    p = await call(c, t, "preview_order")
    rep.check(
        A,
        "small in-budget order does not require ack",
        p.structured.get("requires_explicit_ack") is False,
        p.structured.get("ack_reasons"),
    )
    r = await call(c, t, "place_order", confirmation_id=p.structured["confirmation_id"])
    rep.check(A, "small in-budget order places without acknowledge_total", not r.is_error, r.text[:120])
    if not r.is_error:
        await call(c, t, "cancel_order", order_id=r.structured["order_id"])
    # hard caps passed by the caller
    t = await tok_for(c, budget=5000)
    r = await call(c, t, "add_to_cart", dish_id=d1, qty=2, max_total=price)
    rep.check(
        A,
        "add_to_cart(max_total below the new total) -> OVER_MAX_TOTAL",
        r.is_error and r.code == "OVER_MAX_TOTAL",
        r.text[:120],
    )
    rep.check(A, "...and the cart stays empty", not cart_items(await call(c, t, "view_cart")), "")
    r = await call(c, t, "add_to_cart", dish_id=d1, qty=2, max_total=price * 2 + 100)
    rep.check(A, "add_to_cart within max_total succeeds", not r.is_error, r.text[:120])
    r = await call(c, t, "update_cart_item", dish_id=d1, qty=6, max_total=price * 2 + 100)
    rep.check(
        A,
        "update_cart_item(max_total exceeded) -> OVER_MAX_TOTAL and qty unchanged",
        r.is_error and r.code == "OVER_MAX_TOTAL" and cart_items(await call(c, t, "view_cart")).get(d1) == 2,
        r.text[:120],
    )
    r = await call(c, t, "preview_order", max_total=price)
    rep.check(A, "preview_order(max_total below cart total) is refused", r.is_error, r.text[:120])
    r = await call(c, t, "preview_order", max_total=price * 2 + 100)
    rep.check(A, "preview_order(max_total >= total) works", not r.is_error, r.text[:120])
    await call(c, t, "clear_cart")
    # ETA / spice caps
    e = eta(DB[d1]["prep_minutes"], dist(RB["R001"], "Bengaluru"))
    r = await call(c, t, "add_to_cart", dish_id=d1, qty=1, max_eta_minutes=e - 1)
    rep.check(
        A,
        f"add_to_cart(max_eta_minutes={e - 1}) for a {e}-min dish -> OVER_MAX_ETA",
        r.is_error and r.code == "OVER_MAX_ETA",
        r.text[:120],
    )
    r = await call(c, t, "add_to_cart", dish_id=d1, qty=1, max_eta_minutes=e)
    rep.check(A, f"add_to_cart(max_eta_minutes={e}) boundary passes", not r.is_error, r.text[:120])
    await call(c, t, "clear_cart")
    sp = DB[d1]["spice_level"]
    r = await call(c, t, "add_to_cart", dish_id=d1, qty=1, min_spice=min(5, sp + 1))
    rep.check(
        A,
        "add_to_cart(min_spice above the dish's spice) -> SPICE_MISMATCH",
        r.is_error and r.code == "SPICE_MISMATCH",
        r.text[:120],
    )
    r = await call(c, t, "add_to_cart", dish_id=d1, qty=1, max_spice=max(0, sp - 1))
    rep.check(
        A,
        "add_to_cart(max_spice below the dish's spice) -> SPICE_MISMATCH",
        r.is_error and r.code == "SPICE_MISMATCH",
        r.text[:120],
    )
    # a client that sends 'quantity' instead of 'qty'
    r = await call(c, t, "add_to_cart", dish_id=d1, quantity=3)
    got = cart_items(await call(c, t, "view_cart")).get(d1)
    rep.check(
        A,
        "unknown argument name 'quantity=3' is rejected or aliased (not silently dropped to qty=1)",
        r.is_error or got == 3,
        f"is_error={r.is_error} cart qty={got} msg={(r.structured or {}).get('message') or r.text[:80]}",
    )
    await call(c, t, "clear_cart")

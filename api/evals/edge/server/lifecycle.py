"""Server groups lifecycle and ttl: order status progression with live SSE, and confirmation expiry (slow)."""

import asyncio
import json
import time

from evals.edge.common import call, log
from evals.edge.oracle import DISHES_BY_R, R_BY_CITY, dist, eta
from evals.edge.server.helpers import cart_items, r001_dishes, rep, rest, tok_for


async def t_lifecycle(c):
    A = "lifecycle"
    t = await tok_for(c, "nonveg", [], "Bengaluru", 5000)
    cands = [
        (eta(d["prep_minutes"], dist(r, "Bengaluru")), d["id"], r["id"])
        for r in R_BY_CITY["Bengaluru"]
        if r["is_open"]
        for d in DISHES_BY_R[r["id"]]
    ]
    e0, dish, rid = min(cands)
    await call(c, t, "add_to_cart", dish_id=dish, qty=1)
    p = await call(c, t, "preview_order")
    t_place = time.time()
    o = await call(c, t, "place_order", confirmation_id=p.structured["confirmation_id"])
    oid = o.structured["order_id"]
    rep.info(
        A,
        "lifecycle order",
        f"{oid} dish={dish} restaurant={rid} planned ETA={e0} min (SIM_SPEED=10 => ~{e0 * 6}s real)",
    )
    order = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    seen = []
    sse_events = []

    async def sse():
        try:
            async with c.stream(
                "GET", f"/api/orders/{oid}/events", headers={"Authorization": f"Bearer {t}"}, timeout=400
            ) as resp:
                if resp.status_code != 200:
                    sse_events.append(("HTTP", resp.status_code))
                    return
                ev = None
                async for line in resp.aiter_lines():
                    if line.startswith("event:"):
                        ev = line[6:].strip()
                    elif line.startswith("data:") and ev == "status":
                        try:
                            sse_events.append(
                                (round(time.time() - t_place, 1), json.loads(line[5:])["status"])
                            )
                        except Exception:
                            pass
        except Exception as e:
            sse_events.append(("ERR", repr(e)[:80]))

    sse_task = asyncio.create_task(sse())
    # second order: cancel while ACCEPTED (~+6..12s)
    await call(c, t, "add_to_cart", dish_id=dish, qty=1)
    p2 = await call(c, t, "preview_order")
    o2 = await call(c, t, "place_order", confirmation_id=p2.structured["confirmation_id"])
    oid2 = o2.structured["order_id"]
    t2 = time.time()
    # third order: cancel late, after PREPARING
    await call(c, t, "add_to_cart", dish_id=dish, qty=1)
    p3 = await call(c, t, "preview_order")
    o3 = await call(c, t, "place_order", confirmation_id=p3.structured["confirmation_id"])
    oid3 = o3.structured["order_id"]
    await asyncio.sleep(max(0.0, 8 - (time.time() - t2)))
    st2 = (await call(c, t, "track_order", order_id=oid2)).structured["status"]
    cr = await call(c, t, "cancel_order", order_id=oid2)
    rep.check(
        A,
        f"order cancelled while {st2} succeeds -> CANCELLED",
        not cr.is_error and cr.structured["status"] == "CANCELLED",
        f"status before={st2} {cr.text[:100]}",
    )
    deadline = time.time() + e0 * 6 + 120
    last = None
    cancel_late_done = False
    first_seen = {}
    while time.time() < deadline:
        tr = await call(c, t, "track_order", order_id=oid)
        s = tr.structured
        if s["status"] != last:
            last = s["status"]
            seen.append(
                (round(time.time() - t_place, 1), last, s.get("minutes_remaining"), s.get("cancellable"))
            )
            first_seen.setdefault(last, time.time() - t_place)
        if not cancel_late_done and s["status"] in ("PREPARING", "OUT_FOR_DELIVERY"):
            cl = await call(c, t, "cancel_order", order_id=oid3)
            rep.check(
                A,
                f"cancel while {s['status']} is refused (ORDER_NOT_CANCELLABLE)",
                cl.is_error and cl.code == "ORDER_NOT_CANCELLABLE",
                cl.text[:120],
            )
            cancel_late_done = True
        if s["status"] == "DELIVERED":
            break
        await asyncio.sleep(3)
    statuses = [x[1] for x in seen]
    idx = [order.index(x) for x in statuses if x in order]
    rep.check(
        A,
        "status sequence is monotonic PLACED→ACCEPTED→PREPARING→OUT_FOR_DELIVERY→DELIVERED",
        idx == sorted(idx) and statuses[-1] == "DELIVERED",
        seen,
    )
    rep.info(
        A, "observed transitions (seconds since place_order, status, minutes_remaining, cancellable)", seen
    )
    if "DELIVERED" in first_seen:
        rep.check(
            A,
            f"DELIVERED arrives near the promised ETA ({e0} sim-min ≈ {e0 * 6}s)",
            abs(first_seen["DELIVERED"] - e0 * 6) <= 20,
            f"{first_seen['DELIVERED']:.0f}s vs {e0 * 6}s",
        )
    fin = await call(c, t, "cancel_order", order_id=oid)
    rep.check(
        A,
        "cancelling a DELIVERED order is refused",
        fin.is_error and fin.code == "ORDER_NOT_CANCELLABLE",
        fin.text[:100],
    )
    rs = await rest(c, t, "GET", f"/api/orders/{oid}")
    rep.check(
        A,
        "REST GET /api/orders/{id} agrees with MCP track_order",
        rs.status_code == 200 and rs.json().get("status") == "DELIVERED",
        rs.text[:100],
    )
    # G2 memory + G3 SSE evidence
    um = await call(c, t, "get_usual_order")
    u = um.structured or {}
    rep.check(
        A,
        "get_usual_order remembers the restaurant after orders (G2 memory)",
        u.get("has_history") is True and u.get("usual_restaurant_id") == rid,
        json.dumps(u)[:200],
    )
    await asyncio.sleep(3)
    sse_task.cancel()
    seq = [x[1] for x in sse_events if isinstance(x[0], float)]
    rep.check(
        A,
        "SSE /api/orders/{id}/events pushed status changes through DELIVERED (G3 live tracking)",
        "DELIVERED" in seq and len(seq) >= 3,
        sse_events[:8],
    )
    rep.info(A, "SSE events (t, status)", sse_events)


async def t_ttl(c):
    A = "confirmation"
    t = await tok_for(c)
    d1 = r001_dishes()[0]["id"]
    await call(c, t, "add_to_cart", dish_id=d1, qty=1)
    p = await call(c, t, "preview_order")
    t0 = time.time()
    log(f"[ttl] preview at {time.strftime('%H:%M:%S')}, will try to place after 303s")
    await asyncio.sleep(303)
    r = await call(c, t, "place_order", confirmation_id=p.structured["confirmation_id"])
    rep.check(
        A,
        f"confirmation id is rejected after its 300s TTL (waited {int(time.time() - t0)}s)",
        r.is_error and r.code == "CONFIRMATION_EXPIRED",
        r.text[:140],
    )
    vc = await call(c, t, "view_cart")
    rep.check(
        A,
        "cart is preserved after an expired confirmation; a new preview can be placed",
        cart_items(vc).get(d1) == 1,
        "",
    )
    p2 = await call(c, t, "preview_order")
    r = await call(c, t, "place_order", confirmation_id=p2.structured["confirmation_id"])
    rep.check(A, "new preview after expiry places the order", not r.is_error, r.text[:100])
    if not r.is_error:
        await call(c, t, "cancel_order", order_id=r.structured["order_id"])

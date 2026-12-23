from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.models import Dish, Order, OrderConfirmation, Restaurant


async def _dish(where, pred=lambda d: True) -> Dish:
    async with SessionLocal() as s:
        dishes = (await s.scalars(select(Dish).join(Restaurant).where(*where))).unique().all()
        return next(d for d in dishes if pred(d))


async def test_signup_login_profile(client):
    r = await client.post(
        "/api/auth/signup",
        json={
            "email": "asha@example.com",
            "password": "s3cret-pass",
            "name": "Asha",
            "profile": {"city": "Mumbai", "diet": "jain", "allergens": ["peanut"], "default_budget": 600},
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["user"]["profile"]["diet"] == "jain"
    bad = await client.post("/api/auth/login", json={"email": "asha@example.com", "password": "wrong-pass"})
    assert bad.status_code == 401
    ok = await client.post("/api/auth/login", json={"email": "asha@example.com", "password": "s3cret-pass"})
    headers = {"Authorization": f"Bearer {ok.json()['token']}"}
    me = await client.get("/api/me", headers=headers)
    assert me.json()["profile"]["city"] == "Mumbai"
    assert (await client.get("/api/me")).status_code == 401


async def test_search_respects_diet_price_eta_and_closed(client, make_user):
    h = await make_user(diet="veg", allergens=["peanut"], city="Bengaluru")
    r = (
        await client.get("/api/dishes", params={"max_price": 300, "max_eta": 45, "limit": 50}, headers=h)
    ).json()
    assert r["count"] > 0
    for d in r["dishes"]:
        assert d["veg_type"] == "veg" and "peanut" not in d["allergens"]
        assert d["price"] <= 300 and d["eta_minutes"] <= 45
    rs = (await client.get("/api/restaurants", params={"limit": 30}, headers=h)).json()["restaurants"]
    assert "R013" not in {x["restaurant_id"] for x in rs}  # closed
    assert all(x["is_open"] for x in rs)


async def test_menu_hides_unsafe_dishes(client, make_user):
    h = await make_user(diet="veg")
    menu = (await client.get("/api/restaurants/R001/menu", headers=h)).json()
    assert menu["hidden_unsafe_count"] > 0
    assert all(d["veg_type"] == "veg" for d in menu["dishes"])


async def test_dish_search_does_not_mix_restaurant_branding_with_ingredients(client, make_user):
    h = await make_user(city="Delhi")
    result = (await client.get("/api/dishes", params={"q": "chicken biryani"}, headers=h)).json()
    # Delhi has chicken rolls at Biryani Express 93, but no chicken biryani.
    assert result["count"] and result.get("partial_match")
    branded = (await client.get("/api/restaurants", params={"q": "Biryani Express 93"}, headers=h)).json()
    assert not branded["partial_match"] and branded["restaurants"][0]["restaurant_id"] == "R093"


async def test_add_to_cart_refuses_allergen_and_diet(client, make_user):
    peanut = await _dish(
        [Restaurant.city == "Bengaluru", Restaurant.is_open.is_(True)], lambda d: "peanut" in d.allergens
    )
    h = await make_user(diet="nonveg", allergens=["peanut"])
    r = await client.post("/api/cart/items", json={"dish_id": peanut.id}, headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "DISH_NOT_ALLOWED"

    hv = await make_user(diet="veg")
    r = await client.post("/api/cart/items", json={"dish_id": "D0002"}, headers=hv)  # Chettinad Chicken
    assert r.status_code == 422
    assert (await client.get("/api/cart", headers=hv)).json()["item_count"] == 0


async def test_closed_restaurant_cannot_take_orders(client, make_user):
    closed = await _dish([Restaurant.id == "R013"])
    h = await make_user(diet="nonveg")
    r = await client.post("/api/cart/items", json={"dish_id": closed.id}, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "RESTAURANT_CLOSED"


async def test_cart_is_single_restaurant(client, make_user):
    h = await make_user()
    assert (await client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=h)).status_code == 200
    outside = await _dish([Restaurant.id == "R004"])  # Hyderabad
    r = await client.post("/api/cart/items", json={"dish_id": outside.id, "replace_cart": True}, headers=h)
    assert r.json()["error"]["code"] == "OUTSIDE_DELIVERY_CITY"
    assert (await client.get("/api/cart", headers=h)).json()["restaurant_id"] == "R001"
    other = await _dish([Restaurant.id == "R007"])  # Bengaluru
    r = await client.post("/api/cart/items", json={"dish_id": other.id}, headers=h)
    assert r.json()["error"]["code"] == "CART_HAS_OTHER_RESTAURANT"
    r = await client.post("/api/cart/items", json={"dish_id": other.id, "replace_cart": True}, headers=h)
    assert r.json()["cart"]["restaurant_id"] == "R007"


async def _cart_with(client, headers, dish_id="D0001", qty=1):
    await client.delete("/api/cart", headers=headers)
    r = await client.post("/api/cart/items", json={"dish_id": dish_id, "qty": qty}, headers=headers)
    assert r.status_code == 200, r.text


async def test_place_order_requires_valid_confirmation(client, make_user):
    h = await make_user()
    await _cart_with(client, h)
    r = await client.post("/api/orders", json={"confirmation_id": "made-up"}, headers=h)
    assert r.json()["error"]["code"] == "CONFIRMATION_INVALID"

    prev = (await client.post("/api/orders/preview", headers=h)).json()
    cid = prev["confirmation_id"]

    # another user cannot use it
    other = await make_user()
    await _cart_with(client, other)
    r = await client.post("/api/orders", json={"confirmation_id": cid}, headers=other)
    assert r.json()["error"]["code"] == "CONFIRMATION_INVALID"

    # cart changed after preview
    await client.patch("/api/cart/items/D0001", json={"qty": 2}, headers=h)
    r = await client.post("/api/orders", json={"confirmation_id": cid}, headers=h)
    assert r.json()["error"]["code"] == "CART_CHANGED"

    # expired
    prev = (await client.post("/api/orders/preview", headers=h)).json()
    async with SessionLocal() as s:
        await s.execute(
            update(OrderConfirmation)
            .where(OrderConfirmation.id == prev["confirmation_id"])
            .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await s.commit()
    r = await client.post("/api/orders", json={"confirmation_id": prev["confirmation_id"]}, headers=h)
    assert r.json()["error"]["code"] == "CONFIRMATION_EXPIRED"

    # a newer preview supersedes an older one
    first = (await client.post("/api/orders/preview", headers=h)).json()["confirmation_id"]
    second = (await client.post("/api/orders/preview", headers=h)).json()["confirmation_id"]
    r = await client.post("/api/orders", json={"confirmation_id": first}, headers=h)
    assert r.json()["error"]["code"] == "CONFIRMATION_EXPIRED"

    # happy path, then single use
    r = await client.post("/api/orders", json={"confirmation_id": second}, headers=h)
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["status"] == "PLACED" and order["total"] == 2 * 343
    r = await client.post("/api/orders", json={"confirmation_id": second}, headers=h)
    assert r.json()["error"]["code"] == "CONFIRMATION_USED"
    assert (await client.get("/api/cart", headers=h)).json()["item_count"] == 0


@pytest.mark.parametrize(
    "change",
    [{"address_text": "Another address"}, {"lat": 12.92, "lng": 77.61}, {"default_budget": 50}],
)
async def test_profile_change_needs_fresh_checkout(client, make_user, change):
    h = await make_user()
    await _cart_with(client, h)
    preview = (await client.post("/api/orders/preview", headers=h)).json()
    assert (await client.put("/api/profile", json=change, headers=h)).is_success
    r = await client.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "CART_CHANGED"
    assert not (await client.get("/api/orders", headers=h)).json()["orders"]
    fresh = (await client.post("/api/orders/preview", headers=h)).json()
    assert fresh["requires_explicit_ack"] == ("default_budget" in change)


async def test_cart_quantity_increase_rechecks_food_rules(client, make_user):
    h = await make_user()
    await _cart_with(client, h, "D0002")
    await client.put("/api/profile", json={"diet": "veg"}, headers=h)
    r = await client.patch("/api/cart/items/D0002", json={"qty": 2}, headers=h)
    assert r.json()["error"]["code"] == "DISH_NOT_ALLOWED"
    assert (await client.patch("/api/cart/items/D0002", json={"qty": 0}, headers=h)).is_success


async def test_high_value_needs_acknowledged_total(client, make_user):
    h = await make_user(budget=5000)
    await _cart_with(client, h, "D0001", qty=7)  # 7 x 343 = 2401
    prev = (await client.post("/api/orders/preview", headers=h)).json()
    assert prev["requires_explicit_ack"] and prev["total"] == 2401
    r = await client.post("/api/orders", json={"confirmation_id": prev["confirmation_id"]}, headers=h)
    assert r.json()["error"]["code"] == "ACK_REQUIRED"
    r = await client.post(
        "/api/orders", json={"confirmation_id": prev["confirmation_id"], "acknowledge_total": 2400}, headers=h
    )
    assert r.json()["error"]["code"] == "ACK_REQUIRED"
    r = await client.post(
        "/api/orders", json={"confirmation_id": prev["confirmation_id"], "acknowledge_total": 2401}, headers=h
    )
    assert r.status_code == 201


async def test_preview_max_total(client, make_user):
    h = await make_user()
    await _cart_with(client, h, "D0001", qty=1)
    r = await client.post("/api/orders/preview", json={"max_total": 300}, headers=h)
    assert r.json()["error"]["code"] == "OVER_MAX_TOTAL"


async def test_order_isolation_lifecycle_and_cancel(client, make_user):
    h = await make_user()
    await _cart_with(client, h)
    cid = (await client.post("/api/orders/preview", headers=h)).json()["confirmation_id"]
    order = (await client.post("/api/orders", json={"confirmation_id": cid}, headers=h)).json()
    oid = order["order_id"]

    stranger = await make_user()
    assert (await client.get(f"/api/orders/{oid}", headers=stranger)).status_code == 404
    assert (await client.post(f"/api/orders/{oid}/cancel", headers=stranger)).status_code == 404

    statuses = [t["status"] for t in order["timeline"]]
    assert statuses == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]

    # time travel: move placed_at back so the simulator reports later stages
    async def shift(minutes_simulated: float):
        async with SessionLocal() as s:
            o = await s.get(Order, oid)
            o.placed_at = datetime.now(UTC) - timedelta(seconds=minutes_simulated * 60 / 60)  # SIM_SPEED=60
            await s.commit()

    await shift(2.5)
    t = (await client.get(f"/api/orders/{oid}", headers=h)).json()
    assert t["status"] == "PREPARING" and not t["cancellable"]
    r = await client.post(f"/api/orders/{oid}/cancel", headers=h)
    assert r.json()["error"]["code"] == "ORDER_NOT_CANCELLABLE"
    await shift(order["eta_minutes"] + 5)
    assert (await client.get(f"/api/orders/{oid}", headers=h)).json()["status"] == "DELIVERED"

    # a fresh order can be cancelled while PLACED
    await _cart_with(client, h)
    cid = (await client.post("/api/orders/preview", headers=h)).json()["confirmation_id"]
    oid2 = (await client.post("/api/orders", json={"confirmation_id": cid}, headers=h)).json()["order_id"]
    assert (await client.post(f"/api/orders/{oid2}/cancel", headers=h)).json()["status"] == "CANCELLED"
    stream_url = f"/api/orders/{oid2}/events"
    query = {"token": h["Authorization"].removeprefix("Bearer ")}
    assert (await client.get(stream_url, params=query)).status_code == 401
    stream = await client.get(stream_url, headers=h)
    assert stream.is_success and "event: status" in stream.text and "CANCELLED" in stream.text

    usual = (await client.get("/api/orders/usual", headers=h)).json()
    assert usual["has_history"] and usual["usual_restaurant_id"] == "R001"


async def test_eval_token_contract(client):
    r = await client.post(
        "/api/eval/token", json={"diet": "jain", "allergens": ["gluten"], "city": "Mumbai", "budget": 500}
    )
    assert r.status_code == 200 and set(r.json()) == {"token"}
    p = (await client.get("/api/profile", headers={"Authorization": f"Bearer {r.json()['token']}"})).json()
    assert (
        p["diet"] == "jain"
        and p["allergens"] == ["gluten"]
        and p["city"] == "Mumbai"
        and p["default_budget"] == 500
    )


async def test_delivery_city_changes_cannot_route_an_order_to_another_city(client, make_user):
    invalid = await client.post("/api/eval/token", json={"city": "Atlantis"})
    assert invalid.status_code == 422
    h = await make_user()
    await _cart_with(client, h)
    updated = await client.put("/api/profile", json={"city": "Mumbai"}, headers=h)
    assert updated.json()["address_text"] == "Mumbai city centre"
    add = await client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=h)
    increase = await client.patch("/api/cart/items/D0001", json={"qty": 2}, headers=h)
    for response in (add, increase):
        assert response.status_code == 409 and response.json()["error"]["code"] == "OUTSIDE_DELIVERY_CITY"
    preview = await client.post("/api/orders/preview", headers=h)
    assert preview.json()["error"]["code"] == "OUTSIDE_DELIVERY_CITY"
    assert (await client.patch("/api/cart/items/D0001", json={"qty": 0}, headers=h)).is_success
    assert (await client.put("/api/profile", json={"address_text": "   "}, headers=h)).is_error


async def test_group_cart_rechecks_restaurant_after_opening(client, make_user):
    h = await make_user()
    group = (await client.post("/api/groups", json={"restaurant_id": "R001"}, headers=h)).json()
    url = f"/api/groups/{group['share_code']}/items"
    async with SessionLocal() as session:
        restaurant = await session.get(Restaurant, "R001")
        try:
            restaurant.is_open = False
            await session.commit()
            result = await client.post(url, json={"dish_id": "D0001"}, headers=h)
            assert result.json()["error"]["code"] == "RESTAURANT_CLOSED"
        finally:
            restaurant.is_open = True
            await session.commit()


async def test_group_order_checks_each_member(client, make_user):
    host = await make_user(diet="nonveg")
    friend = await make_user(diet="veg")
    g = (await client.post("/api/groups", json={"restaurant_id": "R001"}, headers=host)).json()
    code = g["share_code"]
    r = await client.post(f"/api/groups/{code}/items", json={"dish_id": "D0002"}, headers=friend)
    assert r.json()["error"]["code"] == "DISH_NOT_ALLOWED"
    assert (
        await client.post(f"/api/groups/{code}/items", json={"dish_id": "D0001"}, headers=friend)
    ).status_code == 200
    assert (
        await client.post(f"/api/groups/{code}/items", json={"dish_id": "D0002"}, headers=host)
    ).status_code == 200
    assert (await client.post(f"/api/groups/{code}/preview", headers=friend)).status_code == 404
    prev = (await client.post(f"/api/groups/{code}/preview", headers=host)).json()
    assert len(prev["items"]) == 2
    order = await client.post("/api/orders", json={"confirmation_id": prev["confirmation_id"]}, headers=host)
    assert order.status_code == 201
    assert (await client.get(f"/api/groups/{code}", headers=friend)).json()["status"] == "ORDERED"

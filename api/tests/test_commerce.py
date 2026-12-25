from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models import Dish, Order, OrderConfirmation, Restaurant
from app.services import cart, catalog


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


async def test_allergen_outside_the_dish_tags_is_checked_by_name_and_disclosed(client, make_user):
    # no Bengaluru restaurant serves fish, so use Hyderabad
    open_in_hyderabad = [Restaurant.city == "Hyderabad", Restaurant.is_open.is_(True)]
    fish = await _dish(open_in_hyderabad, lambda d: d.name.startswith("Fish Fry"))
    other = await _dish(
        [*open_in_hyderabad, Restaurant.id == fish.restaurant_id],
        lambda d: "fish" not in d.name.lower() and d.veg_type == "veg",
    )
    h = await make_user(diet="nonveg", allergens=["fish"], city="Hyderabad")
    refused = await client.post("/api/cart/items", json={"dish_id": fish.id}, headers=h)
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "DISH_NOT_ALLOWED"
    menu = (await client.get(f"/api/restaurants/{fish.restaurant_id}/menu", headers=h)).json()
    assert fish.id not in {d["dish_id"] for d in menu["dishes"]} and menu["hidden_unsafe_count"] > 0

    assert (await client.post("/api/cart/items", json={"dish_id": other.id}, headers=h)).status_code == 200
    cart = (await client.get("/api/cart", headers=h)).json()
    assert any("fish" in w and "only dish names" in w for w in cart["warnings"])
    preview = (await client.post("/api/orders/preview", headers=h)).json()
    assert "only dish names" in preview["instructions"] and preview["allergens_checked"] == ["fish"]


async def test_closed_restaurant_cannot_take_orders(client, make_user):
    closed = await _dish([Restaurant.id == "R013"])
    h = await make_user(diet="nonveg")
    r = await client.post("/api/cart/items", json={"dish_id": closed.id}, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "RESTAURANT_CLOSED"


async def test_a_closed_restaurant_is_reported_as_closed_not_as_missing(client, make_user):
    h = await make_user(diet="nonveg", city="Bengaluru")
    named = (await client.get("/api/restaurants", params={"q": "Spice Junction 13"}, headers=h)).json()
    # looser matches are still offered, but the exact restaurant is reported closed rather than missing
    assert named["partial_match"] and "R013" not in {x["restaurant_id"] for x in named["restaurants"]}
    assert named["note"].startswith("Spice Junction 13 is closed right now")
    listed = await client.get(
        "/api/restaurants", params={"q": "Spice Junction 13", "include_closed": True}, headers=h
    )
    assert [(x["restaurant_id"], x["is_open"]) for x in listed.json()["restaurants"]] == [("R013", False)]
    mumbai = await make_user(diet="nonveg", city="Mumbai")
    only = (await client.get("/api/restaurants", params={"q": "26"}, headers=mumbai)).json()
    assert only["count"] == 0 and only["note"].startswith("Urban Co 26 is closed right now")
    nothing = (await client.get("/api/restaurants", params={"q": "zzzzqqq"}, headers=h)).json()
    assert nothing["count"] == 0 and "closed" not in nothing["note"]


async def test_restaurant_search_matches_what_a_user_types_not_only_restaurant_names(client, make_user):
    h = await make_user(city="Bengaluru")
    by_dish = (await client.get("/api/restaurants", params={"q": "dosa", "limit": 30}, headers=h)).json()
    found = {r["restaurant_id"]: r for r in by_dish["restaurants"]}
    # Chaat Hub 1 is not named after dosa; it is found through its Mysore Masala Dosa
    assert "R001" in found and "dosa" not in found["R001"]["name"].lower()
    assert found["R001"]["matching_dishes"]
    assert all("dosa" in d["name"].lower() for d in found["R001"]["matching_dishes"])
    async with SessionLocal() as s:
        cuisine = (await s.get(Restaurant, "R001")).cuisine
    by_cuisine = (await client.get("/api/restaurants", params={"q": cuisine, "limit": 30}, headers=h)).json()
    assert "R001" in {r["restaurant_id"] for r in by_cuisine["restaurants"]}


@pytest.mark.parametrize(
    ("hours", "at", "open_"),
    [
        ("10:00-23:00", "10:00", True),
        ("10:00-23:00", "22:59", True),
        ("10:00-23:00", "23:00", False),
        ("10:00-23:00", "09:59", False),
        ("18:00-02:00", "23:30", True),  # overnight windows wrap past midnight
        ("18:00-02:00", "01:59", True),
        ("18:00-02:00", "02:00", False),
        ("18:00-02:00", "12:00", False),
        ("whenever", "03:00", True),  # hours we cannot read never close a restaurant
    ],
)
def test_opening_hours_window(hours, at, open_):
    hh, mm = map(int, at.split(":"))
    now = datetime(2026, 1, 5, hh, mm, tzinfo=catalog.IST)
    assert catalog.open_now(SimpleNamespace(open_hours=hours), now) is open_


async def test_opening_hours_only_close_a_restaurant_when_enforcement_is_on(client, make_user, monkeypatch):
    # every restaurant is outside its hours; the dataset's 10:00-23:00 would otherwise close the city at night
    monkeypatch.setattr(catalog, "open_now", lambda r, now=None: False)
    h = await make_user(diet="nonveg")
    assert get_settings().enforce_open_hours is False
    assert (await client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=h)).status_code == 200
    assert (await client.get("/api/restaurants", headers=h)).json()["count"] > 0

    monkeypatch.setattr(get_settings(), "enforce_open_hours", True)
    refused = await client.post("/api/cart/items", json={"dish_id": "D0001"}, headers=h)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "RESTAURANT_CLOSED"
    assert "opening hours" in refused.json()["error"]["message"]
    assert (await client.get("/api/restaurants", headers=h)).json()["count"] == 0
    everything = (await client.get("/api/restaurants", params={"include_closed": True}, headers=h)).json()
    assert everything["count"] > 0 and not any(r["is_open"] for r in everything["restaurants"])


async def test_an_add_is_applied_to_the_current_quantity_not_to_a_stale_read(client, make_user, monkeypatch):
    h = await make_user(diet="nonveg")
    body = {"dish_id": "D0001"}

    async def quantity() -> int:
        return (await client.get("/api/cart", headers=h)).json()["items"][0]["qty"]

    async def add(**extra):
        return await client.post("/api/cart/items", json={**body, **extra}, headers=h)

    assert (await add()).status_code == 200
    real_items, raced = cart._items, False

    async def read_then_race(session, user_id):
        # a second request lands after this one has read the cart and before it writes
        nonlocal raced
        snapshot = await real_items(session, user_id)
        if not raced:
            raced = True
            assert (await add(qty=1)).status_code == 200
        return snapshot

    monkeypatch.setattr(cart, "_items", read_then_race)
    assert (await add()).status_code == 200
    assert await quantity() == 3  # 1 + the racing add + this one; a stale read would have given 2

    # the per-dish cap holds even when the pre-check ran on a stale quantity
    assert (await add(qty=16)).status_code == 200 and await quantity() == 19
    raced = False
    rejected = (await add()).json()
    assert rejected["error"]["code"] == "INVALID_QUANTITY" and await quantity() == 20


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

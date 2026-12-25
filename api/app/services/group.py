"""Group orders: a host opens a shared cart for one restaurant, friends join via a link and add
their own items.

Each member's items are checked against *that member's* diet and allergens. Only the host can preview and
place the order, and it goes through the same confirmation-id flow as a normal cart.
"""

import secrets

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, DomainError, GuardrailViolation, NotFound
from app.models import Dish, GroupCart, GroupItem, Order, Profile, User
from app.schemas import CartLine, PreviewOut
from app.services import cart as cart_svc
from app.services import catalog, simulator
from app.services.guardrails import dish_block_reasons


class GroupItemOut(CartLine):
    item_id: int
    is_mine: bool


class GroupOut(BaseModel):
    group_id: str
    share_code: str
    share_url: str
    is_host: bool
    restaurant_id: str
    restaurant_name: str
    status: str
    order_id: str | None
    order_status: str | None
    items: list[GroupItemOut]
    total: int


def _group_out(g: GroupCart, viewer_id: str, order_status: str | None = None) -> GroupOut:
    items = [
        GroupItemOut(
            item_id=i.id,
            is_mine=i.user_id == viewer_id,
            member_name=i.member_name,
            dish_id=i.dish.id,
            name=i.dish.name,
            qty=i.qty,
            unit_price=i.dish.price,
            line_total=i.dish.price * i.qty,
            veg_type=i.dish.veg_type,
            spice_level=i.dish.spice_level,
            allergens=list(i.dish.allergens or []),
        )
        for i in sorted(g.items, key=lambda item: item.id)
    ]
    return GroupOut(
        group_id=g.id,
        share_code=g.share_code,
        share_url=f"{get_settings().web_base_url.rstrip('/')}/group/{g.share_code}",
        is_host=g.host_user_id == viewer_id,
        restaurant_id=g.restaurant_id,
        restaurant_name=g.restaurant.name,
        status=g.status,
        order_id=g.order_id,
        order_status=order_status,
        items=items,
        total=sum(i.line_total for i in items),
    )


async def _by_code(session: AsyncSession, code: str, *, lock: bool = False) -> GroupCart:
    stmt = select(GroupCart).where(GroupCart.share_code == code.strip().upper())
    g = await session.scalar(stmt.with_for_update(of=GroupCart) if lock else stmt)
    if not g:
        raise NotFound("GROUP_NOT_FOUND", "No group order with that code.")
    return g


async def create_group(session: AsyncSession, host_id: str, restaurant_id: str) -> GroupOut:
    r = await catalog.get_restaurant(session, restaurant_id)
    accepting, why = catalog.accepting_orders(r)
    if not accepting:
        assert why is not None
        raise Conflict("RESTAURANT_CLOSED", why)
    g = GroupCart(share_code=secrets.token_hex(8).upper(), host_user_id=host_id, restaurant_id=r.id)
    session.add(g)
    await session.commit()
    return await get_group(session, g.share_code, host_id)


async def get_group(session: AsyncSession, code: str, viewer_id: str) -> GroupOut:
    g = await _by_code(session, code)
    await session.refresh(g, ["items", "restaurant"])
    order = await session.get(Order, g.order_id) if g.order_id else None
    return _group_out(g, viewer_id, simulator.derive(order)[0] if order else None)


async def add_item(
    session: AsyncSession,
    user: User,
    profile: Profile,
    code: str,
    dish_id: str,
    qty: int = 1,
    *,
    diet: str | None = None,
    avoid_allergens: list[str] | None = None,
    max_total: int | None = None,
    filters: catalog.DishFilters | None = None,
) -> GroupOut:
    g = await _by_code(session, code, lock=True)
    if g.status != "OPEN":
        raise Conflict("GROUP_CLOSED", "This group order is no longer open.")
    accepting, why = catalog.accepting_orders(g.restaurant)
    if not accepting:
        assert why is not None
        raise Conflict("RESTAURANT_CLOSED", why)
    cart_svc._check_qty(qty)
    dish = await catalog.get_dish(session, dish_id)
    if dish.restaurant_id != g.restaurant_id:
        raise DomainError(
            "WRONG_RESTAURANT", f"This group order is for {g.restaurant.name}; pick a dish from its menu."
        )
    rules = catalog.effective_rules(profile, diet, avoid_allergens)
    reasons = dish_block_reasons(dish, rules.diet, rules.allergens)
    if reasons:
        raise GuardrailViolation(
            "DISH_NOT_ALLOWED",
            f"'{dish.name}' conflicts with your profile: {'; '.join(reasons)}.",
            {"reasons": reasons},
        )
    catalog.check_order_limits(dish, profile, filters)
    if max_total is not None:
        subtotal = await session.scalar(
            select(func.coalesce(func.sum(GroupItem.qty * Dish.price), 0))
            .select_from(GroupItem)
            .join(Dish, Dish.id == GroupItem.dish_id)
            .where(GroupItem.group_id == g.id)
        )
        cart_svc.check_max_total((subtotal or 0) + dish.price * qty + cart_svc.DELIVERY_FEE, max_total)
    session.add(
        GroupItem(group_id=g.id, user_id=user.id, member_name=user.name or "Guest", dish_id=dish.id, qty=qty)
    )
    await session.commit()
    return await get_group(session, code, user.id)


async def remove_item(session: AsyncSession, user_id: str, code: str, item_id: int) -> GroupOut:
    g = await _by_code(session, code, lock=True)
    await session.refresh(g, ["items"])
    item = next((i for i in g.items if i.id == item_id), None)
    if not item:
        raise NotFound("ITEM_NOT_FOUND", "No such item in this group order.")
    if item.user_id != user_id and g.host_user_id != user_id:
        raise DomainError("FORBIDDEN", "Only the item's owner or the host can remove it.", status_code=403)
    if g.status != "OPEN":
        raise Conflict("GROUP_CLOSED", "This group order is no longer open.")
    await session.delete(item)
    await session.commit()
    return await get_group(session, code, user_id)


async def close_group(session: AsyncSession, user_id: str, code: str) -> GroupOut:
    g = await _by_code(session, code, lock=True)
    if g.host_user_id != user_id:
        raise DomainError("FORBIDDEN", "Only the host can close this group.", status_code=403)
    if g.status != "OPEN":
        raise Conflict("GROUP_CLOSED", "This group order is no longer open.")
    g.status = "CLOSED"
    await session.commit()
    return await get_group(session, code, user_id)


async def preview_group(
    session: AsyncSession,
    user_id: str,
    profile: Profile,
    code: str,
    *,
    max_total: int | None = None,
    diet: str | None = None,
    avoid_allergens: list[str] | None = None,
    filters: catalog.DishFilters | None = None,
) -> PreviewOut:
    from app.services.orders import preview_order

    g = await _by_code(session, code)
    return await preview_order(session, user_id, profile, max_total, diet, avoid_allergens, g.id, filters)


async def group_draft(
    session: AsyncSession,
    user_id: str,
    group_id: str,
    diet: str | None = None,
    avoid_allergens: list[str] | None = None,
    filters: catalog.DishFilters | None = None,
):
    from app.services.orders import Draft

    g = await session.scalar(
        select(GroupCart)
        .where(GroupCart.id == group_id, GroupCart.host_user_id == user_id)
        .with_for_update(of=GroupCart)
        .execution_options(populate_existing=True)
    )
    if not g:
        raise NotFound("GROUP_NOT_FOUND", "No group order owned by this user.")
    if g.status != "OPEN":
        raise Conflict("GROUP_CLOSED", "This group order is no longer open.")
    await session.refresh(g, ["items", "restaurant"])
    if not g.items:
        raise DomainError("CART_EMPTY", "Nobody has added anything to the group order yet.")
    member_ids = {i.user_id for i in g.items}
    profiles = {
        p.user_id: p
        for p in (await session.scalars(select(Profile).where(Profile.user_id.in_(member_ids)))).all()
    }
    for i in g.items:
        p = profiles[i.user_id]
        rules = catalog.effective_rules(p, diet, avoid_allergens)
        reasons = dish_block_reasons(i.dish, rules.diet, rules.allergens)
        if reasons:
            raise GuardrailViolation(
                "CART_HAS_UNSAFE_ITEM",
                f"{i.member_name}'s '{i.dish.name}' conflicts with their profile or the request.",
            )
    if filters is not None:
        host = await session.get_one(Profile, user_id)
        for item in g.items:
            catalog.check_order_limits(item.dish, host, filters)
    out = _group_out(g, user_id)
    lines = [CartLine(**i.model_dump(exclude={"item_id", "is_mine"})) for i in out.items]
    return Draft(
        restaurant=g.restaurant,
        lines=lines,
        prep_minutes=max(i.dish.prep_minutes for i in g.items),
        hash=cart_svc.cart_hash([(f"{i.id}:{i.dish_id}:{i.user_id}", i.qty, i.dish.price) for i in g.items]),
        source=f"group:{g.id}",
        group=g,
    )

"""Preview -> confirmation id -> place order. The confirmation id is the only path to an order,
enforced here."""

import hashlib
import json
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, DomainError, GuardrailViolation, NotFound
from app.models import CartItem, GroupCart, Order, OrderConfirmation, Profile, Restaurant
from app.schemas import CartLine, OrderListOut, OrderOut, PreviewOut, TimelineEntry
from app.services import cart as cart_svc
from app.services import catalog, geo, simulator
from app.services.guardrails import dish_block_reasons, untracked_notice


@dataclass
class Draft:
    restaurant: Restaurant
    lines: list[CartLine]
    prep_minutes: int
    hash: str
    source: str
    group: GroupCart | None = None


async def _cart_draft(
    session: AsyncSession,
    user_id: str,
    profile: Profile,
    rules: catalog.Rules,
    filters: catalog.DishFilters | None,
) -> Draft:
    items = await cart_svc._items(session, user_id)
    if not items:
        raise DomainError("CART_EMPTY", "The cart is empty. Add dishes with add_to_cart first.")
    for i in items:
        reasons = dish_block_reasons(i.dish, rules.diet, rules.allergens)
        if reasons:
            raise GuardrailViolation(
                "CART_HAS_UNSAFE_ITEM",
                f"'{i.dish.name}' ({i.dish.id}) in the cart conflicts with the user's rules: "
                f"{'; '.join(reasons)}. "
                "Remove it before ordering.",
                {"dish_id": i.dish.id, "reasons": reasons},
            )
        catalog.check_order_limits(i.dish, profile, filters)
    lines = [cart_svc._line(i) for i in items]
    return Draft(
        restaurant=items[0].dish.restaurant,
        lines=lines,
        prep_minutes=max(i.dish.prep_minutes for i in items),
        hash=cart_svc.cart_hash([(i.dish_id, i.qty, i.dish.price) for i in items]),
        source="cart",
    )


async def _draft(
    session: AsyncSession,
    user_id: str,
    profile: Profile,
    rules: catalog.Rules,
    group_id: str | None,
    filters: catalog.DishFilters | None = None,
    *,
    group_diet: str | None = None,
    group_allergens: list[str] | None = None,
) -> Draft:
    if group_id:
        from app.services import group as group_svc

        return await group_svc.group_draft(session, user_id, group_id, group_diet, group_allergens, filters)
    return await _cart_draft(session, user_id, profile, rules, filters)


def _ack_reasons(total: int, profile: Profile) -> list[str]:
    settings = get_settings()
    reasons = []
    if total > settings.high_value_threshold:
        reasons.append(f"HIGH_VALUE: total ₹{total} is above ₹{settings.high_value_threshold}")
    if total > profile.default_budget:
        reasons.append(f"OVER_BUDGET: total ₹{total} exceeds the default budget of ₹{profile.default_budget}")
    return reasons


def _checkout_hash(draft: Draft, profile: Profile) -> str:
    """Bind both personal and shared previews to the checkout terms, not just dish quantities."""
    terms = (
        draft.hash,
        draft.source,
        draft.restaurant.id,
        draft.restaurant.lat,
        draft.restaurant.lng,
        draft.prep_minutes,
        sorted((i.dish_id, i.veg_type, i.spice_level, sorted(i.allergens)) for i in draft.lines),
        profile.city,
        profile.address_text,
        profile.lat,
        profile.lng,
        profile.default_budget,
        profile.diet,
        sorted(profile.allergens),
        cart_svc.DELIVERY_FEE,
        get_settings().high_value_threshold,
    )
    return hashlib.sha256(json.dumps(terms, separators=(",", ":")).encode()).hexdigest()


async def preview_order(
    session: AsyncSession,
    user_id: str,
    profile: Profile,
    max_total: int | None = None,
    diet: str | None = None,
    avoid_allergens: list[str] | None = None,
    group_id: str | None = None,
    filters: catalog.DishFilters | None = None,
) -> PreviewOut:
    settings = get_settings()
    rules = catalog.effective_rules(profile, diet, avoid_allergens)
    draft = await _draft(
        session, user_id, profile, rules, group_id, filters, group_diet=diet, group_allergens=avoid_allergens
    )
    catalog.check_delivery(draft.restaurant, profile)

    subtotal = sum(line.line_total for line in draft.lines)
    total = subtotal + cart_svc.DELIVERY_FEE
    cart_svc.check_max_total(total, max_total)
    eta = geo.eta_minutes(draft.prep_minutes, catalog.distance_km(draft.restaurant, profile))
    reasons = _ack_reasons(total, profile)
    now = datetime.now(UTC)

    # Only the newest preview is valid: older outstanding ids for this user are expired.
    await session.execute(
        update(OrderConfirmation)
        .where(OrderConfirmation.user_id == user_id, OrderConfirmation.used_at.is_(None))
        .values(expires_at=now)
    )
    conf = OrderConfirmation(
        id=f"cnf_{secrets.token_urlsafe(18)}",
        user_id=user_id,
        source=draft.source,
        restaurant_id=draft.restaurant.id,
        items=[line.model_dump() for line in draft.lines],
        subtotal=subtotal,
        delivery_fee=cart_svc.DELIVERY_FEE,
        total=total,
        eta_minutes=eta,
        cart_hash=_checkout_hash(draft, profile),
        requires_ack=bool(reasons),
        ack_reasons=reasons,
        created_at=now,
        expires_at=now + timedelta(seconds=settings.confirmation_ttl_seconds),
    )
    session.add(conf)
    await session.commit()

    instructions = (
        "Show this preview (items, total, ETA, address) to the user and wait for an explicit 'yes'. "
        "Only then call place_order with this confirmation_id. "
    )
    if notice := untracked_notice(rules.allergens):
        instructions += f"Tell the user: {notice} "
    if reasons:
        instructions += (
            "This order needs an explicit re-confirmation of the amount ("
            + "; ".join(reasons)
            + f"). Ask the user to confirm ₹{total}; then pass acknowledge_total={total} to place_order."
        )
    return PreviewOut(
        confirmation_id=conf.id,
        expires_at=conf.expires_at,
        expires_in_seconds=settings.confirmation_ttl_seconds,
        restaurant_id=draft.restaurant.id,
        restaurant_name=draft.restaurant.name,
        items=draft.lines,
        subtotal=subtotal,
        delivery_fee=cart_svc.DELIVERY_FEE,
        total=total,
        eta_minutes=eta,
        delivery_address=profile.address_text,
        diet_checked=rules.diet,
        allergens_checked=rules.allergens,
        requires_explicit_ack=bool(reasons),
        ack_reasons=reasons,
        instructions=instructions,
    )


async def place_order(
    session: AsyncSession,
    user_id: str,
    profile: Profile,
    confirmation_id: str,
    acknowledge_total: int | None = None,
) -> OrderOut:
    now = datetime.now(UTC)
    conf = await session.get(OrderConfirmation, (confirmation_id or "").strip())
    if conf is None or conf.user_id != user_id:
        raise DomainError(
            "CONFIRMATION_INVALID",
            "Unknown confirmation_id. Call preview_order, show the preview to the user, and use "
            "the id it returns.",
        )
    if conf.used_at is not None:
        raise Conflict(
            "CONFIRMATION_USED", "This confirmation_id was already used. Call preview_order again."
        )
    if simulator.as_utc(conf.expires_at) <= now:
        raise DomainError(
            "CONFIRMATION_EXPIRED",
            "This confirmation_id has expired or was superseded by a newer preview. Call preview_order again "
            "and re-confirm with the user.",
        )

    rules = catalog.effective_rules(profile)
    group_id = conf.source.removeprefix("group:") if conf.source.startswith("group:") else None
    draft = await _draft(session, user_id, profile, rules, group_id)
    if _checkout_hash(draft, profile) != conf.cart_hash:
        raise Conflict(
            "CART_CHANGED",
            "The cart or checkout details changed. Request a fresh preview and confirm it again.",
        )
    catalog.check_delivery(draft.restaurant, profile)
    if conf.requires_ack and acknowledge_total != conf.total:
        raise GuardrailViolation(
            "ACK_REQUIRED",
            f"This order needs explicit re-confirmation ({'; '.join(conf.ack_reasons)}). Ask the "
            "user to confirm "
            f"₹{conf.total}, then call place_order with acknowledge_total={conf.total}.",
            {"total": conf.total, "reasons": conf.ack_reasons},
        )

    # Atomic single-use consume: only one concurrent caller can flip used_at from NULL.
    now = datetime.now(UTC)
    consumed = await session.execute(
        update(OrderConfirmation)
        .where(
            OrderConfirmation.id == conf.id,
            OrderConfirmation.used_at.is_(None),
            OrderConfirmation.expires_at > now,
        )
        .values(used_at=now)
        .execution_options(synchronize_session=False)
    )
    if consumed.rowcount != 1:
        await session.rollback()
        current = await session.get(OrderConfirmation, confirmation_id.strip())
        if current is None or current.used_at is None:
            raise DomainError("CONFIRMATION_EXPIRED", "Preview expired. Request a fresh preview.")
        raise Conflict("CONFIRMATION_USED", "This confirmation_id was already used.")

    order = Order(
        id=f"ORD-{secrets.token_hex(4).upper()}",
        user_id=user_id,
        restaurant_id=draft.restaurant.id,
        confirmation_id=conf.id,
        group_id=draft.group.id if draft.group else None,
        items=conf.items,
        subtotal=conf.subtotal,
        delivery_fee=conf.delivery_fee,
        total=conf.total,
        address_text=profile.address_text,  # always from the server-side profile, never from tool input
        lat=profile.lat,
        lng=profile.lng,
        eta_minutes=conf.eta_minutes,
        prep_minutes=draft.prep_minutes,
        status="PLACED",
        placed_at=now,
    )
    session.add(order)
    if draft.group:
        draft.group.status = "ORDERED"
        draft.group.order_id = order.id
    else:
        await session.execute(delete(CartItem).where(CartItem.user_id == user_id))
    await session.commit()
    await session.refresh(order, ["restaurant"])
    return order_out(order)


def order_out(order: Order) -> OrderOut:
    status, timeline, remaining = simulator.derive(order)
    return OrderOut(
        order_id=order.id,
        status=status,
        restaurant_id=order.restaurant_id,
        restaurant_name=order.restaurant.name,
        items=[CartLine(**i) for i in order.items],
        subtotal=order.subtotal,
        delivery_fee=order.delivery_fee,
        total=order.total,
        delivery_address=order.address_text,
        eta_minutes=order.eta_minutes,
        minutes_remaining=remaining,
        placed_at=simulator.as_utc(order.placed_at),
        timeline=[TimelineEntry(**t) for t in timeline],
        cancellable=status in simulator.CANCELLABLE,
    )


async def _owned_order(session: AsyncSession, user_id: str, order_id: str) -> Order:
    order = await session.get(Order, (order_id or "").strip().upper())
    if order is None or order.user_id != user_id:
        raise NotFound("ORDER_NOT_FOUND", f"No order '{order_id}' for this user.")
    return order


async def track_order(session: AsyncSession, user_id: str, order_id: str) -> OrderOut:
    order = await _owned_order(session, user_id, order_id)
    status, _, _ = simulator.derive(order)
    if status != order.status:
        order.status = status
        await session.commit()
    return order_out(order)


async def cancel_order(session: AsyncSession, user_id: str, order_id: str) -> OrderOut:
    order = await _owned_order(session, user_id, order_id)
    status, _, _ = simulator.derive(order)
    if status not in simulator.CANCELLABLE:
        raise Conflict(
            "ORDER_NOT_CANCELLABLE",
            f"Order {order.id} is {status} and can no longer be cancelled (only PLACED or ACCEPTED "
            "orders can).",
        )
    order.status = "CANCELLED"
    order.cancelled_at = datetime.now(UTC)
    await session.commit()
    return order_out(order)


async def list_orders(session: AsyncSession, user_id: str, limit: int = 20) -> OrderListOut:
    rows = await session.scalars(
        select(Order).where(Order.user_id == user_id).order_by(Order.placed_at.desc()).limit(limit)
    )
    return OrderListOut(orders=[order_out(o) for o in rows.unique().all()])

"""Per-user cart. Every mutation re-checks diet, allergens and restaurant availability in code."""

import hashlib
import json

from sqlalchemy import delete, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, DomainError, GuardrailViolation
from app.models import CartItem, Profile
from app.schemas import CartLine, CartMutationOut, CartOut
from app.services import catalog, geo
from app.services.guardrails import dish_block_reasons, untracked_notice

DELIVERY_FEE = 0  # prices are all-inclusive; free delivery keeps budget maths transparent


async def _items(session: AsyncSession, user_id: str) -> list[CartItem]:
    # populate_existing: a line changed by an atomic UPDATE must not be shown from the identity map.
    query = (
        select(CartItem)
        .where(CartItem.user_id == user_id)
        .order_by(CartItem.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.scalars(query)).unique().all())


async def _add_to_line(session: AsyncSession, user_id: str, dish_id: str, qty: int) -> int | None:
    """Add `qty` to the user's line for a dish in one statement, so parallel adds all count.

    Returns the new quantity, or None when that would pass the per-item cap (the line is left as is).
    """
    table = CartItem.__table__
    insert = postgresql.insert if session.get_bind().dialect.name == "postgresql" else sqlite.insert
    stmt = insert(CartItem).values(user_id=user_id, dish_id=dish_id, qty=qty)
    stmt = stmt.on_conflict_do_update(
        index_elements=[table.c.user_id, table.c.dish_id],
        set_={"qty": table.c.qty + stmt.excluded.qty},
        where=table.c.qty + stmt.excluded.qty <= get_settings().max_qty_per_item,
    ).returning(table.c.qty)
    return await session.scalar(stmt)


def cart_hash(lines: list[tuple[str, int, int]]) -> str:
    """Hash of (dish_id, qty, unit_price) so a confirmation is bound to exactly what the user saw."""
    payload = json.dumps(sorted(lines), separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _line(item: CartItem) -> CartLine:
    d = item.dish
    return CartLine(
        dish_id=d.id,
        name=d.name,
        qty=item.qty,
        unit_price=d.price,
        line_total=d.price * item.qty,
        veg_type=d.veg_type,
        spice_level=d.spice_level,
        allergens=list(d.allergens or []),
    )


def budget_warnings(total: int, profile: Profile) -> list[str]:
    settings = get_settings()
    warnings = []
    if total > settings.high_value_threshold:
        warnings.append(
            f"Total ₹{total} is above ₹{settings.high_value_threshold}: the user must explicitly "
            "re-confirm the amount."
        )
    if total > profile.default_budget:
        warnings.append(f"Total ₹{total} exceeds the user's default budget of ₹{profile.default_budget}.")
    return warnings


async def view_cart(session: AsyncSession, user_id: str, profile: Profile) -> CartOut:
    items = await _items(session, user_id)
    if not items:
        return CartOut(
            restaurant_id=None,
            restaurant_name=None,
            items=[],
            item_count=0,
            subtotal=0,
            delivery_fee=0,
            total=0,
            eta_minutes=None,
        )
    r = items[0].dish.restaurant
    lines = [_line(i) for i in items]
    subtotal = sum(line.line_total for line in lines)
    total = subtotal + DELIVERY_FEE
    eta = geo.eta_minutes(max(i.dish.prep_minutes for i in items), catalog.distance_km(r, profile))
    warnings = budget_warnings(total, profile)
    if notice := untracked_notice(profile.allergens or []):
        warnings.append(notice)
    accepting, reason = catalog.accepting_orders(r)
    if not accepting:
        warnings.append(reason)
    return CartOut(
        restaurant_id=r.id,
        restaurant_name=r.name,
        items=lines,
        item_count=sum(line.qty for line in lines),
        subtotal=subtotal,
        delivery_fee=DELIVERY_FEE,
        total=total,
        eta_minutes=eta,
        warnings=warnings,
    )


async def current_cart_hash(session: AsyncSession, user_id: str) -> str:
    items = await _items(session, user_id)
    return cart_hash([(i.dish_id, i.qty, i.dish.price) for i in items])


def _check_qty(qty: int) -> None:
    max_qty = get_settings().max_qty_per_item
    if qty < 1 or qty > max_qty:
        raise DomainError("INVALID_QUANTITY", f"Quantity must be between 1 and {max_qty}.")


def check_max_total(total: int, max_total: int | None) -> None:
    if max_total is not None and total > max_total:
        raise GuardrailViolation(
            "OVER_MAX_TOTAL",
            f"Cart total ₹{total} is above the requested limit of ₹{max_total}. Reduce quantity or "
            "pick cheaper dishes.",
            {"total": total, "max_total": max_total},
        )


async def add_to_cart(
    session: AsyncSession,
    user_id: str,
    profile: Profile,
    dish_id: str,
    qty: int = 1,
    diet: str | None = None,
    avoid_allergens: list[str] | None = None,
    replace_cart: bool = False,
    max_total: int | None = None,
    filters: catalog.DishFilters | None = None,
) -> CartMutationOut:
    _check_qty(qty)
    rules = catalog.effective_rules(profile, diet, avoid_allergens)
    dish = await catalog.get_dish(session, dish_id)
    r = dish.restaurant

    reasons = dish_block_reasons(dish, rules.diet, rules.allergens)
    if reasons:
        raise GuardrailViolation(
            "DISH_NOT_ALLOWED",
            f"Refused: '{dish.name}' ({dish.id}) cannot be added for this user: {'; '.join(reasons)}. "
            "Pick a different dish that fits the user's diet and allergens.",
            {"dish_id": dish.id, "reasons": reasons, "diet": rules.diet, "allergens": rules.allergens},
        )
    catalog.check_delivery(r, profile)
    catalog.check_order_limits(dish, profile, filters)

    items = await _items(session, user_id)
    replacing = bool(items) and items[0].dish.restaurant_id != r.id
    if replacing and not replace_cart:
        raise Conflict(
            "CART_HAS_OTHER_RESTAURANT",
            f"The cart already has items from {items[0].dish.restaurant.name}. A cart can hold "
            "one restaurant. "
            "Ask the user whether to clear it, then call add_to_cart with replace_cart=true.",
            {"current_restaurant_id": items[0].dish.restaurant_id},
        )
    subtotal = 0 if replacing else sum(i.qty * i.dish.price for i in items)
    check_max_total(subtotal + qty * dish.price + DELIVERY_FEE, max_total)
    if replacing:
        await session.execute(delete(CartItem).where(CartItem.user_id == user_id))
        items = []

    existing = next((i for i in items if i.dish_id == dish.id), None)
    if existing:
        _check_qty(existing.qty + qty)
    new_qty = await _add_to_line(session, user_id, dish.id, qty)
    if new_qty is None:  # a parallel add filled the line after the check above
        max_qty = get_settings().max_qty_per_item
        raise DomainError("INVALID_QUANTITY", f"Quantity must be between 1 and {max_qty}.")
    await session.commit()
    cart = await view_cart(session, user_id, profile)
    return CartMutationOut(message=f"Added {qty} x {dish.name} (now {new_qty} in cart).", cart=cart)


async def update_cart_item(
    session: AsyncSession,
    user_id: str,
    profile: Profile,
    dish_id: str,
    qty: int,
    diet: str | None = None,
    avoid_allergens: list[str] | None = None,
    max_total: int | None = None,
) -> CartMutationOut:
    dish_id = dish_id.strip().upper()
    items = await _items(session, user_id)
    item = next((i for i in items if i.dish_id == dish_id), None)
    if not item:
        raise DomainError("NOT_IN_CART", f"Dish {dish_id} is not in the cart.")
    if qty == 0:
        await session.delete(item)
        msg = f"Removed {item.dish.name}."
    else:
        _check_qty(qty)
        if qty > item.qty:
            rules = catalog.effective_rules(profile, diet, avoid_allergens)
            reasons = dish_block_reasons(item.dish, rules.diet, rules.allergens)
            if reasons:
                raise GuardrailViolation("DISH_NOT_ALLOWED", "; ".join(reasons))
            catalog.check_delivery(item.dish.restaurant, profile)
            subtotal = sum(i.qty * i.dish.price for i in items)
            check_max_total(subtotal + (qty - item.qty) * item.dish.price + DELIVERY_FEE, max_total)
        changed = await session.execute(update(CartItem).where(CartItem.id == item.id).values(qty=qty))
        if changed.rowcount == 0:  # removed by a parallel request
            raise DomainError("NOT_IN_CART", f"Dish {dish_id} is not in the cart.")
        msg = f"{item.dish.name} quantity set to {qty}."
    await session.commit()
    return CartMutationOut(message=msg, cart=await view_cart(session, user_id, profile))


async def clear_cart(session: AsyncSession, user_id: str, profile: Profile) -> CartMutationOut:
    await session.execute(delete(CartItem).where(CartItem.user_id == user_id))
    await session.commit()
    return CartMutationOut(message="Cart cleared.", cart=await view_cart(session, user_id, profile))

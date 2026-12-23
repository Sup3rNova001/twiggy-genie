"""Preference memory: what does this user usually order?"""

from collections import Counter

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Order
from app.schemas import UsualOut


async def usual(session: AsyncSession, user_id: str) -> UsualOut:
    orders = (
        (
            await session.scalars(
                select(Order)
                .where(Order.user_id == user_id, Order.status != "CANCELLED")
                .order_by(Order.placed_at.desc())
                .limit(30)
            )
        )
        .unique()
        .all()
    )
    if not orders:
        return UsualOut(has_history=False, order_count=0, summary="No past orders yet.")
    by_restaurant = Counter(o.restaurant_id for o in orders)
    rid, count = by_restaurant.most_common(1)[0]
    name = next(o.restaurant.name for o in orders if o.restaurant_id == rid)
    dish_counts: Counter[tuple[str, str]] = Counter()
    for o in orders:
        if o.restaurant_id == rid:
            for item in o.items:
                dish_counts[(item["dish_id"], item["name"])] += item["qty"]
    dishes = [{"dish_id": d, "name": n, "times_ordered": c} for (d, n), c in dish_counts.most_common(3)]
    summary = (
        f"Ordered {len(orders)} time(s); usual restaurant is {name} ({rid}, {count} orders). "
        f"Favourites there: {', '.join(d['name'] for d in dishes)}."
    )
    return UsualOut(
        has_history=True,
        order_count=len(orders),
        usual_restaurant_id=rid,
        usual_restaurant_name=name,
        usual_dishes=dishes,
        last_order_id=orders[0].id,
        summary=summary,
    )

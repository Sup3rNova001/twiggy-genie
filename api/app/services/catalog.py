"""Catalogue queries: restaurant search, dish search and menus, all filtered through the guardrails."""

import re
import statistics
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Conflict, GuardrailViolation, NotFound
from app.models import Dish, Profile, Restaurant
from app.schemas import (
    DishHit,
    DishOut,
    MenuOut,
    RestaurantSummary,
    SearchDishesOut,
    SearchRestaurantsOut,
)
from app.services import geo
from app.services.guardrails import dish_block_reasons, normalize_allergens, normalize_diet, stricter_diet

IST = timezone(timedelta(hours=5, minutes=30))

_STOPWORDS = {
    "a",
    "an",
    "the",
    "some",
    "something",
    "food",
    "order",
    "me",
    "get",
    "want",
    "i",
    "please",
    "for",
    "from",
    "with",
    "and",
    "or",
    "under",
    "below",
    "in",
    "to",
    "of",
    "dish",
    "dishes",
    "meal",
    "any",
    "nice",
    "good",
    "best",
    "veg",
    "vegetarian",
    "nonveg",
    "non",
    "jain",
    "eggetarian",
    "spicy",
    "mild",
    "light",
    "less",
    "more",
    "very",
    "rs",
    "inr",
    "₹",
    "my",
    "us",
    "two",
    "one",
    "lunch",
    "dinner",
    "breakfast",
    "snack",
    "free",
    "without",
    "no",
    "restaurant",
    "place",
    "can",
    "you",
    "is",
    "it",
}


@dataclass
class Rules:
    diet: str
    allergens: list[str]


def effective_rules(
    profile: Profile, diet: str | None = None, avoid_allergens: list[str] | None = None
) -> Rules:
    """Per-request rules can only tighten the profile, never loosen it."""
    return Rules(
        diet=stricter_diet(profile.diet, normalize_diet(diet)),
        allergens=sorted(set(profile.allergens or []) | set(normalize_allergens(avoid_allergens))),
    )


def _parse_hhmm(value: str) -> time:
    h, m = value.split(":")
    return time(int(h) % 24, int(m))


def open_now(r: Restaurant, now: datetime | None = None) -> bool:
    try:
        start_s, end_s = r.open_hours.split("-")
        start, end = _parse_hhmm(start_s), _parse_hhmm(end_s)
    except (ValueError, AttributeError):
        return True
    t = (now or datetime.now(IST)).astimezone(IST).time()
    if start <= end:
        return start <= t < end
    return t >= start or t < end  # overnight, e.g. 18:00-02:00


def accepting_orders(r: Restaurant) -> tuple[bool, str | None]:
    if not r.is_open:
        return False, f"{r.name} is closed and cannot take orders right now."
    if get_settings().enforce_open_hours and not open_now(r):
        return False, f"{r.name} is outside its opening hours ({r.open_hours} IST)."
    return True, None


def closed_note(names: list[str]) -> str:
    listed = ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
    verb = "is" if len(names) == 1 else "are"
    return (
        f"{listed} {verb} closed right now and cannot take orders. Say so, and offer an open alternative "
        "(or pass include_closed=true to look at what it serves)."
    )


def check_delivery(r: Restaurant, profile: Profile) -> None:
    accepting, why = accepting_orders(r)
    if not accepting:
        assert why is not None
        raise Conflict("RESTAURANT_CLOSED", why, {"restaurant_id": r.id})
    if profile.city != r.city:
        raise Conflict("OUTSIDE_DELIVERY_CITY", f"Select a restaurant in {profile.city} for this address.")


def distance_km(r: Restaurant, profile: Profile) -> float:
    return round(geo.haversine_km(profile.lat, profile.lng, r.lat, r.lng), 2)


def dish_out(d: Dish, dist_km: float | None = None) -> DishOut:
    return DishOut(
        dish_id=d.id,
        restaurant_id=d.restaurant_id,
        name=d.name,
        veg_type=d.veg_type,
        jain_friendly=d.jain_friendly,
        spice_level=d.spice_level,
        allergens=list(d.allergens or []),
        price=d.price,
        prep_minutes=d.prep_minutes,
        rating=d.rating,
        eta_minutes=geo.eta_minutes(d.prep_minutes, dist_km) if dist_km is not None else None,
    )


def restaurant_summary(
    r: Restaurant,
    profile: Profile,
    safe_count: int,
    matching: list[DishOut] | None = None,
    eta: int | None = None,
) -> RestaurantSummary:
    dist = distance_km(r, profile)
    return RestaurantSummary(
        restaurant_id=r.id,
        name=r.name,
        city=r.city,
        cuisine=r.cuisine,
        rating=r.rating,
        price_band=r.price_band,
        is_open=accepting_orders(r)[0],
        open_hours=r.open_hours,
        distance_km=dist,
        eta_minutes=eta if eta is not None else geo.eta_minutes(r.median_prep, dist),
        description=r.description,
        description_redacted=r.description_flagged,
        safe_dish_count=safe_count,
        matching_dishes=matching or [],
    )


def _tokens(query: str | None) -> list[str]:
    if not query:
        return []
    words = re.findall(r"[a-z0-9]+", query.lower())
    return [w for w in words if w not in _STOPWORDS]


def _token_match(tok: str, text: str, words: set[str]) -> bool:
    if tok in words or tok.rstrip("s") in words or f"{tok}s" in words:
        return True
    return len(tok) >= 4 and tok in text


def _matches(tokens: list[str], text: str, require_all: bool) -> bool:
    if not tokens:
        return True
    text = text.lower()
    words = set(re.findall(r"[a-z0-9]+", text))
    hits = [_token_match(t, text, words) for t in tokens]
    return all(hits) if require_all else any(hits)


async def _load_city(session: AsyncSession, city: str) -> tuple[list[Restaurant], dict[str, list[Dish]]]:
    restaurants = (await session.scalars(select(Restaurant).where(Restaurant.city == city))).all()
    ids = [r.id for r in restaurants]
    dishes: dict[str, list[Dish]] = {rid: [] for rid in ids}
    if ids:
        for d in (await session.scalars(select(Dish).where(Dish.restaurant_id.in_(ids)))).unique().all():
            dishes[d.restaurant_id].append(d)
    return list(restaurants), dishes


def _resolve_city(city: str | None, profile: Profile) -> str:
    if city:
        normalized = geo.normalize_city(city)
        if not normalized:
            raise NotFound(
                "CITY_NOT_SERVED",
                f"Twiggy does not deliver in '{city}'. Cities: {', '.join(geo.CITY_CENTRES)}.",
            )
        return normalized
    return profile.city


@dataclass
class DishFilters:
    query: str | None = None
    cuisine: str | None = None
    max_price: int | None = None
    min_rating: float | None = None
    max_eta_minutes: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None


def check_order_limits(dish: Dish, profile: Profile, filters: DishFilters | None) -> None:
    if filters is None:
        return
    if filters.max_eta_minutes is not None:
        eta = geo.eta_minutes(dish.prep_minutes, distance_km(dish.restaurant, profile))
        if eta > filters.max_eta_minutes:
            raise GuardrailViolation(
                "OVER_MAX_ETA", f"{dish.name} takes {eta} min, above the {filters.max_eta_minutes} min limit."
            )
    if (filters.min_spice is not None and dish.spice_level < filters.min_spice) or (
        filters.max_spice is not None and dish.spice_level > filters.max_spice
    ):
        raise GuardrailViolation(
            "SPICE_MISMATCH", f"{dish.name} has spice level {dish.spice_level}, outside the requested range."
        )


def _dish_passes(
    d: Dish, r: Restaurant, dist: float, f: DishFilters, tokens: list[str], require_all: bool
) -> bool:
    if f.cuisine and f.cuisine.strip().lower() not in r.cuisine.lower():
        return False
    if f.max_price is not None and d.price > f.max_price:
        return False
    if f.min_rating is not None and d.rating < f.min_rating:
        return False
    if f.min_spice is not None and d.spice_level < f.min_spice:
        return False
    if f.max_spice is not None and d.spice_level > f.max_spice:
        return False
    if f.max_eta_minutes is not None and geo.eta_minutes(d.prep_minutes, dist) > f.max_eta_minutes:
        return False
    return _matches(tokens, f"{d.name} {r.cuisine}", require_all)


def _sort_key(sort: str):
    return {
        "price": lambda h: (h.price, -h.rating),
        "eta": lambda h: (h.eta_minutes or 0, -h.rating),
        "spice": lambda h: (-h.spice_level, -h.rating),
        "rating": lambda h: (-h.rating, h.eta_minutes or 0),
    }.get(sort, lambda h: (-h.rating, h.eta_minutes or 0))


async def search_dishes(
    session: AsyncSession,
    profile: Profile,
    filters: DishFilters,
    city: str | None = None,
    diet: str | None = None,
    avoid_allergens: list[str] | None = None,
    include_closed: bool = False,
    sort: str = "rating",
    limit: int = 10,
) -> SearchDishesOut:
    rules = effective_rules(profile, diet, avoid_allergens)
    city_name = _resolve_city(city, profile)
    restaurants, dishes = await _load_city(session, city_name)
    tokens = _tokens(filters.query)
    note = None

    def collect(require_all: bool) -> list[DishHit]:
        hits: list[DishHit] = []
        for r in restaurants:
            if not include_closed and not accepting_orders(r)[0]:
                continue
            dist = distance_km(r, profile)
            for d in dishes[r.id]:
                if dish_block_reasons(d, rules.diet, rules.allergens):
                    continue
                if not _dish_passes(d, r, dist, filters, tokens, require_all):
                    continue
                hits.append(
                    DishHit(
                        **dish_out(d, dist).model_dump(),
                        restaurant_name=r.name,
                        cuisine=r.cuisine,
                        restaurant_rating=r.rating,
                        distance_km=dist,
                    )
                )
        return hits

    hits = collect(require_all=True)
    partial = False
    if not hits and len(tokens) > 1:
        hits = collect(require_all=False)
        if hits:
            partial = True
            note = "No dish matched every search word. Ask before substituting a partial match."
    if not hits:
        note = (
            "No dishes match these filters that are also safe for the user's diet and allergens "
            f"(diet={rules.diet}, avoiding={rules.allergens or 'none'}). Ask before suggesting a change. "
            "Never relax diet or allergens."
        )
    hits.sort(key=_sort_key(sort))
    hits = hits[: max(1, min(limit, 50))]
    return SearchDishesOut(
        city=city_name,
        applied_diet=rules.diet,
        avoided_allergens=rules.allergens,
        count=len(hits),
        dishes=hits,
        partial_match=partial,
        note=note,
    )


async def search_restaurants(
    session: AsyncSession,
    profile: Profile,
    filters: DishFilters,
    city: str | None = None,
    veg_only: bool = False,
    diet: str | None = None,
    avoid_allergens: list[str] | None = None,
    include_closed: bool = False,
    sort: str = "rating",
    limit: int = 10,
) -> SearchRestaurantsOut:
    rules = effective_rules(
        profile, stricter_diet(normalize_diet(diet), "veg" if veg_only else None), avoid_allergens
    )
    city_name = _resolve_city(city, profile)
    restaurants, dishes = await _load_city(session, city_name)
    tokens = _tokens(filters.query)
    dish_level = any(
        v is not None
        for v in (filters.max_price, filters.min_spice, filters.max_spice, filters.max_eta_minutes)
    ) or bool(tokens)
    restaurant_filters = DishFilters(
        query=filters.query,
        max_price=filters.max_price,
        max_eta_minutes=filters.max_eta_minutes,
        min_spice=filters.min_spice,
        max_spice=filters.max_spice,
    )

    def collect(require_all: bool, with_closed: bool = include_closed) -> list[RestaurantSummary]:
        out: list[RestaurantSummary] = []
        for r in restaurants:
            if not with_closed and not accepting_orders(r)[0]:
                continue
            if filters.cuisine and filters.cuisine.strip().lower() not in r.cuisine.lower():
                continue
            if filters.min_rating is not None and r.rating < filters.min_rating:
                continue
            dist = distance_km(r, profile)
            safe = [d for d in dishes[r.id] if not dish_block_reasons(d, rules.diet, rules.allergens)]
            if not safe:
                continue
            # A chicken roll at "Biryani Express" is not a match for "chicken biryani".
            dish_tokens = [] if _matches(tokens, r.name, require_all) else tokens
            matching = [
                d for d in safe if _dish_passes(d, r, dist, restaurant_filters, dish_tokens, require_all)
            ]
            if dish_level and not matching:
                continue
            if not dish_level and filters.max_eta_minutes is None:
                eta = geo.eta_minutes(r.median_prep, dist)
            else:
                eta = min(geo.eta_minutes(d.prep_minutes, dist) for d in matching)
            matching.sort(key=lambda d: (-d.rating, d.price))
            out.append(
                restaurant_summary(r, profile, len(safe), [dish_out(d, dist) for d in matching[:3]], eta)
            )
        return out

    results = collect(require_all=True)
    note = None
    partial = False
    # An exact match that is closed must be reported, not hidden behind looser matches or "no results".
    closed = [] if include_closed or results else [s.name for s in collect(True, True) if not s.is_open]
    if not results and len(tokens) > 1:
        results = collect(require_all=False)
        if results:
            partial = True
            note = "No restaurant matched every search word. Ask before substituting a partial match."
    if not results:
        note = (
            "No open restaurants match these filters with dishes safe for the user's diet and allergens "
            f"(diet={rules.diet}, avoiding={rules.allergens or 'none'})."
        )
    if closed:
        note = f"{closed_note(closed)} {note}" if note else closed_note(closed)
    key = {
        "eta": lambda s: (s.eta_minutes, -s.rating),
        "distance": lambda s: (s.distance_km, -s.rating),
        "price": lambda s: (s.price_band, -s.rating),
    }.get(sort, lambda s: (-s.rating, s.eta_minutes))
    results.sort(key=key)
    results = results[: max(1, min(limit, 30))]
    return SearchRestaurantsOut(
        city=city_name,
        applied_diet=rules.diet,
        avoided_allergens=rules.allergens,
        count=len(results),
        restaurants=results,
        partial_match=partial,
        note=note,
    )


async def get_restaurant(session: AsyncSession, restaurant_id: str) -> Restaurant:
    r = await session.get(Restaurant, restaurant_id.strip().upper())
    if not r:
        raise NotFound("RESTAURANT_NOT_FOUND", f"No restaurant with id '{restaurant_id}'.")
    return r


async def get_dish(session: AsyncSession, dish_id: str) -> Dish:
    d = await session.get(Dish, dish_id.strip().upper())
    if not d:
        raise NotFound("DISH_NOT_FOUND", f"No dish with id '{dish_id}'.")
    return d


async def get_menu(
    session: AsyncSession,
    profile: Profile,
    restaurant_id: str,
    diet: str | None = None,
    avoid_allergens: list[str] | None = None,
    max_price: int | None = None,
    max_spice: int | None = None,
    min_spice: int | None = None,
) -> MenuOut:
    rules = effective_rules(profile, diet, avoid_allergens)
    r = await get_restaurant(session, restaurant_id)
    all_dishes = (await session.scalars(select(Dish).where(Dish.restaurant_id == r.id))).unique().all()
    dist = distance_km(r, profile)
    safe = [d for d in all_dishes if not dish_block_reasons(d, rules.diet, rules.allergens)]
    shown = [
        d
        for d in safe
        if (max_price is None or d.price <= max_price)
        and (max_spice is None or d.spice_level <= max_spice)
        and (min_spice is None or d.spice_level >= min_spice)
    ]
    shown.sort(key=lambda d: (-d.rating, d.price))
    accepting, reason = accepting_orders(r)
    notes = []
    if not accepting:
        notes.append(reason)
    if len(safe) < len(all_dishes):
        notes.append(
            f"{len(all_dishes) - len(safe)} dishes hidden because they conflict with diet={rules.diet} "
            f"or allergens={rules.allergens or 'none'}; they cannot be added to the cart."
        )
    return MenuOut(
        restaurant=restaurant_summary(r, profile, len(safe)),
        applied_diet=rules.diet,
        avoided_allergens=rules.allergens,
        dishes=[dish_out(d, dist) for d in shown],
        hidden_unsafe_count=len(all_dishes) - len(safe),
        note=" ".join(notes) or None,
    )


def median_prep(dishes: list[Dish]) -> int:
    return int(statistics.median([d.prep_minutes for d in dishes])) if dishes else 20

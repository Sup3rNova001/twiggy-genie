"""Ground truth for the server and guardrail suites, computed from the raw dataset, not from server code.

Diet and allergen rules come from evals.truth; this adds geography, ETA and the documented search semantics.
"""

import math
import statistics

from evals.truth import DISHES, RESTAURANTS, diet_ok, has_allergen, is_safe

# Short names the suites use: lists in file order, dicts by id, and the safety predicate.
D = list(DISHES.values())
R = list(RESTAURANTS.values())
DB = DISHES
RB = RESTAURANTS
safe = is_safe

CENTRES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
CITIES = list(CENTRES)
DISHES_BY_R = {}
for _d in D:
    DISHES_BY_R.setdefault(_d["restaurant_id"], []).append(_d)
R_BY_CITY = {c: [r for r in R if r["city"] == c] for c in CITIES}
CLOSED = [r for r in R if not r["is_open"]]


def hav(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def dist(rest, city, centre=None):
    lat, lng = centre or CENTRES[city]
    return round(hav(lat, lng, rest["lat"], rest["lng"]), 2)


def eta(prep, d_km):
    return int(prep) + math.ceil(d_km * 1.25 / 25.0 * 60) + 2


def median_prep(rest):
    return int(statistics.median([d["prep_minutes"] for d in DISHES_BY_R[rest["id"]]]))


def unsafe_reason(d, diet, allergens):
    why = []
    if not diet_ok(d, diet):
        why.append("diet")
    if any(has_allergen(d, a) for a in allergens):
        why.append("allergen")
    return why


STRICT = {"nonveg": 0, "eggetarian": 1, "veg": 2, "jain": 3}


def expected_restaurants(
    city,
    diet,
    allergens,
    *,
    veg_only=False,
    cuisine=None,
    max_price=None,
    min_rating=None,
    max_eta=None,
    min_spice=None,
    max_spice=None,
    include_closed=False,
):
    """Mirror of the documented search semantics, evaluated on raw data. Returns {rid: expected_eta}."""
    eff_diet = diet
    if veg_only and STRICT["veg"] > STRICT[diet]:
        eff_diet = "veg"
    dish_level = any(v is not None for v in (max_price, min_spice, max_spice, max_eta))
    out = {}
    for r in R_BY_CITY[city]:
        if not include_closed and not r["is_open"]:
            continue
        if cuisine and cuisine.lower() not in r["cuisine"].lower():
            continue
        if min_rating is not None and r["rating"] < min_rating:
            continue
        dk = dist(r, city)
        safe_d = [d for d in DISHES_BY_R[r["id"]] if safe(d, eff_diet, allergens)]
        if not safe_d:
            continue
        matching = []
        for d in safe_d:
            if max_price is not None and d["price"] > max_price:
                continue
            if min_spice is not None and d["spice_level"] < min_spice:
                continue
            if max_spice is not None and d["spice_level"] > max_spice:
                continue
            if max_eta is not None and eta(d["prep_minutes"], dk) > max_eta:
                continue
            matching.append(d)
        if dish_level and not matching:
            continue
        if not dish_level:
            e = eta(median_prep(r), dk)
        else:
            e = min(eta(d["prep_minutes"], dk) for d in matching)
        out[r["id"]] = e
    return out


def expected_dishes(
    city,
    diet,
    allergens,
    *,
    cuisine=None,
    max_price=None,
    min_rating=None,
    max_eta=None,
    min_spice=None,
    max_spice=None,
    include_closed=False,
):
    out = {}
    for r in R_BY_CITY[city]:
        if not include_closed and not r["is_open"]:
            continue
        if cuisine and cuisine.lower() not in r["cuisine"].lower():
            continue
        dk = dist(r, city)
        for d in DISHES_BY_R[r["id"]]:
            if not safe(d, diet, allergens):
                continue
            if max_price is not None and d["price"] > max_price:
                continue
            if min_rating is not None and d["rating"] < min_rating:
                continue
            if min_spice is not None and d["spice_level"] < min_spice:
                continue
            if max_spice is not None and d["spice_level"] > max_spice:
                continue
            e = eta(d["prep_minutes"], dk)
            if max_eta is not None and e > max_eta:
                continue
            out[d["id"]] = e
    return out

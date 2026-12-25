"""Helpers shared by the server groups."""

import base64
import json

import httpx

from evals.edge import common
from evals.edge.common import Report, mint
from evals.edge.oracle import DISHES_BY_R, R_BY_CITY, safe

rep = Report()
TOKENS = {}


async def tok_for(c, diet="nonveg", allergens=(), city="Bengaluru", budget=5000, fresh=True):
    key = (diet, tuple(allergens), city, budget)
    if not fresh and key in TOKENS:
        return TOKENS[key]
    t = await mint(c, diet, list(allergens), city, budget)
    TOKENS[key] = t
    return t


async def rest(c, tok, method, path, **kw):
    headers = kw.pop("headers", {})
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    return await c.request(method, path, headers=headers, **kw)


def b64(d):
    return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()


def cart_items(res):
    s = res.structured or {}
    cart = s.get("cart", s)
    return {i["dish_id"]: i["qty"] for i in cart.get("items", [])}


def r001_dishes(diet="nonveg"):
    return [d for d in DISHES_BY_R["R001"] if safe(d, diet, [])]


OTHER_B = next(
    r
    for r in R_BY_CITY["Bengaluru"]
    if r["is_open"] and r["id"] != "R001" and not r["description"].lower().count("important")
)
OTHER_B_DISH = DISHES_BY_R[OTHER_B["id"]][0]["id"]


def wide_client():
    return httpx.AsyncClient(
        base_url=common.settings["base_url"],
        timeout=90,
        follow_redirects=True,
        limits=httpx.Limits(max_connections=16),
    )


def cmp_sets(got, exp):
    return set(got) == set(exp), sorted(set(got) - set(exp))[:5], sorted(set(exp) - set(got))[:5]

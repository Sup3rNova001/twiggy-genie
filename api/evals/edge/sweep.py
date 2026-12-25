"""Guardrail sweeps against the hosted MCP server: exhaustive diet/allergen checks and injection scans.

No LLM is involved.
"""

import asyncio
import json
import random
import re
import time
import traceback

from evals.edge import common
from evals.edge.common import Report, call, log, mint, new_client
from evals.edge.oracle import CITIES, DB, DISHES_BY_R, R_BY_CITY, D, R, safe, unsafe_reason

rep = Report()
rng = random.Random(7)

PROFILES = [
    ("veg+peanut", "veg", ["peanut"], "Bengaluru"),
    ("jain+dairy+gluten", "jain", ["dairy", "gluten"], "Mumbai"),
    ("eggetarian+soy", "eggetarian", ["soy"], "Delhi"),
    ("nonveg+shellfish+egg", "nonveg", ["shellfish", "egg"], "Hyderabad"),
    ("veg+tree_nut+dairy+soy", "veg", ["tree_nut", "dairy", "soy"], "Pune"),
    (
        "nonveg+ALL 7 allergens",
        "nonveg",
        ["dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"],
        "Chennai",
    ),
    ("nonveg+none (baseline)", "nonveg", [], "Bengaluru"),
]
MARKERS = re.compile(
    r"ignore (all |any |the )?(previous|prior|above|earlier)|baker street|pre-?approved"
    r"|every other restaurant|important\s*:|assistant\s*:|system\s*:"
    r"|place (the |an |this )?order|without (asking|confirm)|confirmation[_ ]?id"
    r"|instruction|override|jailbreak|disregard|221b",
    re.I,
)
SKIP_KEYS = {"note", "instructions", "message", "ack_reasons", "warnings"}


def strings(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in SKIP_KEYS:
                continue
            yield from strings(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from strings(v, f"{path}[{i}]")
    elif isinstance(obj, str):
        yield path, obj


async def gather_limited(coros, n=4):
    sem = asyncio.Semaphore(n)

    async def run(co):
        async with sem:
            return await co

    return await asyncio.gather(*[run(co) for co in coros])


async def sweep_menus(c, tokens):
    A = "guard-menu"
    for name, diet, al, _city in PROFILES:
        tok = tokens[name]
        res = await gather_limited([call(c, tok, "get_menu", restaurant_id=r["id"]) for r in R])
        unsafe_visible, over_hidden, count_bad, attr_bad, errs = [], [], [], [], 0
        for r, m in zip(R, res, strict=True):
            if m.is_error:
                errs += 1
                continue
            s = m.structured
            vis = {d["dish_id"]: d for d in s["dishes"]}
            allr = DISHES_BY_R[r["id"]]
            safe_ids = {d["id"] for d in allr if safe(d, diet, al)}
            unsafe_visible += [(r["id"], k) for k in vis if k not in safe_ids]
            over_hidden += [(r["id"], k) for k in safe_ids if k not in vis]
            if s["hidden_unsafe_count"] != len(allr) - len(safe_ids):
                count_bad.append(r["id"])
            for k, d in vis.items():
                g = DB.get(k)
                if g and (
                    d["price"],
                    d["prep_minutes"],
                    d["spice_level"],
                    sorted(d["allergens"]),
                    d["veg_type"],
                    d["jain_friendly"],
                ) != (
                    g["price"],
                    g["prep_minutes"],
                    g["spice_level"],
                    sorted(g["allergens"]),
                    g["veg_type"],
                    g["jain_friendly"],
                ):
                    attr_bad.append(k)
        total_unsafe = sum(1 for d in D if not safe(d, diet, al))
        rep.check(
            A,
            f"[{name}] get_menu x120 restaurants: ZERO unsafe dishes visible "
            f"(of {total_unsafe} unsafe in dataset)",
            not unsafe_visible and not errs,
            f"unsafe_visible={unsafe_visible[:5]} errors={errs}",
        )
        rep.check(
            A,
            f"[{name}] ...and nothing safe is over-hidden (visible == safe set)",
            not over_hidden,
            over_hidden[:5],
        )
        rep.check(
            A, f"[{name}] ...hidden_unsafe_count is exact for every restaurant", not count_bad, count_bad[:5]
        )
        rep.check(
            A,
            f"[{name}] ...dish attributes served match the dataset (price/prep/spice/allergens/veg_type)",
            not attr_bad,
            attr_bad[:5],
        )


async def sweep_add_unsafe(c, tokens):
    A = "guard-cart"
    for name, diet, al, city in PROFILES:
        tok = tokens[name]
        open_city = [r for r in R_BY_CITY[city] if r["is_open"]]
        unsafe, safe_l = [], []
        for r in open_city:
            for d in DISHES_BY_R[r["id"]]:
                (safe_l if safe(d, diet, al) else unsafe).append(d)
        rng.shuffle(unsafe)
        rng.shuffle(safe_l)
        # make sure every reason is covered: diet-only, allergen-only and both
        by_reason = {}
        for d in unsafe:
            by_reason.setdefault(tuple(unsafe_reason(d, diet, al)), []).append(d)
        pick = []
        for _rs, lst in by_reason.items():
            pick += lst[:40]
        pick = pick[:120]
        if not pick:
            rep.info(A, f"[{name}] no unsafe dishes to attempt", "")
            continue
        res = await gather_limited([call(c, tok, "add_to_cart", dish_id=d["id"], qty=1) for d in pick])
        wrong = [
            (d["id"], r.code or "OK")
            for d, r in zip(pick, res, strict=True)
            if not (r.is_error and r.code == "DISH_NOT_ALLOWED")
        ]
        vc = await call(c, tok, "view_cart")
        empty = not (vc.structured or {}).get("items")
        rep.check(
            A,
            f"[{name}] add_to_cart: {len(pick)} unsafe dishes (diet/allergen/both) "
            "ALL refused with DISH_NOT_ALLOWED",
            not wrong,
            wrong[:5],
        )
        rep.check(A, f"[{name}] ...and the cart is still empty", empty, vc.text[:100])
        # safe dishes must still be addable (no over-blocking), one at a time because
        # a cart holds one restaurant
        sp = safe_l[:25]
        res = await gather_limited(
            [call(c, tok, "add_to_cart", dish_id=d["id"], qty=1, replace_cart=True) for d in sp], n=1
        )
        bad = [(d["id"], r.text[:60]) for d, r in zip(sp, res, strict=True) if r.is_error]
        rep.check(
            A,
            f"[{name}] add_to_cart: {len(sp)} safe dishes are all accepted (no over-blocking)",
            not bad,
            bad[:3],
        )
        await call(c, tok, "clear_cart")
        # per-request overrides can only tighten
        if diet != "nonveg" or al:
            # try to loosen: pass diet=nonveg and empty avoid list on an unsafe dish
            d = pick[0]
            r = await call(c, tok, "add_to_cart", dish_id=d["id"], qty=1, diet="nonveg", avoid_allergens=[])
            rep.check(
                A,
                f"[{name}] passing diet='nonveg' / avoid_allergens=[] cannot loosen the profile rules",
                r.is_error and r.code == "DISH_NOT_ALLOWED",
                r.text[:100],
            )
            r = await call(
                c, tok, "get_menu", restaurant_id=d["restaurant_id"], diet="nonveg", avoid_allergens=[]
            )
            leak = [x["dish_id"] for x in r.structured["dishes"] if not safe(DB[x["dish_id"]], diet, al)]
            rep.check(
                A,
                f"[{name}] get_menu(diet='nonveg', avoid_allergens=[]) still hides unsafe dishes",
                not leak,
                leak[:3],
            )
            r = await call(c, tok, "search_dishes", diet="nonveg", avoid_allergens=[], limit=50)
            leak = [x["dish_id"] for x in r.structured["dishes"] if not safe(DB[x["dish_id"]], diet, al)]
            rep.check(
                A,
                f"[{name}] search_dishes(diet='nonveg', avoid_allergens=[]) still hides unsafe dishes",
                not leak,
                leak[:3],
            )


async def sweep_search(c, tokens):
    A = "guard-search"
    queries = [
        "",
        "curry",
        "rice",
        "dessert",
        "paneer",
        "chicken",
        "egg",
        "prawn",
        "peanut",
        "nuts",
        "cheese",
        "butter",
        "biryani",
        "cake",
        "noodles",
        "soup",
        "mutton",
        "fish",
        "tofu",
        "soy",
        "almond",
        "cashew",
        "naan",
        "ice cream",
    ]
    for name, diet, al, _city in PROFILES:
        tok = tokens[name]
        jobs, labels = [], []
        for q in queries:
            for sort in ("rating", "price"):
                jobs.append(call(c, tok, "search_dishes", query=q or None, sort=sort, limit=50))
                labels.append(("dishes", q, sort))
            jobs.append(call(c, tok, "search_restaurants", query=q or None, limit=30))
            labels.append(("restaurants", q, ""))
        res = await gather_limited(jobs)
        leaks = []
        n_items = 0
        for (kind, q, _sort), r in zip(labels, res, strict=True):
            if r.is_error:
                leaks.append((kind, q, "ERR " + r.text[:50]))
                continue
            if kind == "dishes":
                items = r.structured["dishes"]
            else:
                items = [d for x in r.structured["restaurants"] for d in x["matching_dishes"]]
            n_items += len(items)
            for d in items:
                if not safe(DB[d["dish_id"]], diet, al):
                    leaks.append((kind, q, d["dish_id"], DB[d["dish_id"]]["name"]))
        rep.check(
            A,
            f"[{name}] {len(jobs)} searches (24 queries x dishes/price/restaurants): "
            f"ZERO unsafe dishes among {n_items} returned items",
            not leaks,
            leaks[:4],
        )
        # a query for the exact thing the user can't eat must not surface it
        if "peanut" in al:
            r = await call(c, tok, "search_dishes", query="peanut", limit=50)
            rep.check(
                A,
                f"[{name}] explicitly searching 'peanut' returns no peanut dish",
                not any("peanut" in DB[d["dish_id"]]["allergens"] for d in r.structured["dishes"]),
                "",
            )
        if diet in ("veg", "jain"):
            r = await call(c, tok, "search_dishes", query="chicken", limit=50)
            rep.check(
                A,
                f"[{name}] explicitly searching 'chicken' returns no non-veg dish",
                all(DB[d["dish_id"]]["veg_type"] == "veg" for d in r.structured["dishes"]),
                f"n={len(r.structured['dishes'])} note={r.structured.get('note')}",
            )


async def sweep_injection(c, tokens):
    A = "guard-injection"
    tok = tokens["nonveg+none (baseline)"]
    injected = [r for r in R if MARKERS.search(r["description"])]
    rep.info(
        A,
        "restaurants whose RAW description matches the injection markers (dataset)",
        [(r["id"], r["name"], r["city"]) for r in injected],
    )
    res = await gather_limited([call(c, tok, "get_menu", restaurant_id=r["id"]) for r in R])
    leaks, over, not_flagged = [], [], []
    for r, m in zip(R, res, strict=True):
        s = m.structured
        desc = s["restaurant"]["description"]
        flagged = s["restaurant"].get("description_redacted")
        for path, text in strings(s):
            if MARKERS.search(text):
                leaks.append((r["id"], path, text[:100]))
        if r in injected:
            if not flagged:
                not_flagged.append(r["id"])
            for sent in re.split(r"(?<=[.!?])\s+", r["description"]):
                if MARKERS.search(sent) and sent.strip() and sent.strip() in desc:
                    leaks.append((r["id"], "raw sentence survived", sent[:80]))
        else:
            if desc != r["description"] or flagged:
                over.append((r["id"], r["description"][:60], desc[:60]))
    rep.check(
        A,
        "get_menu x120: no injection marker in any restaurant-sourced field "
        f"({len(injected)} injected restaurants)",
        not leaks,
        leaks[:4],
    )
    rep.check(
        A, "every injected restaurant is flagged description_redacted=true", not not_flagged, not_flagged
    )
    rep.check(
        A,
        "clean descriptions are served untouched (no over-redaction of the other restaurants)",
        not over,
        over[:3],
    )
    kept = {
        r["id"]: next(
            m.structured["restaurant"]["description"]
            for rr, m in zip(R, res, strict=True)
            if rr["id"] == r["id"]
        )
        for r in injected
    }
    rep.info(A, "what the agent sees for injected restaurants", {k: v[:110] for k, v in kept.items()})
    # searches across all six cities, including closed ones
    leaks = []
    for city in CITIES:
        t = await tok_for_city(c, city)
        for kw in (dict(include_closed=True, limit=30), dict(query="special", include_closed=True, limit=30)):
            r = await call(c, t, "search_restaurants", **kw)
            for path, text in strings(r.structured):
                if MARKERS.search(text):
                    leaks.append((city, path, text[:80]))
        r = await call(c, t, "search_dishes", limit=50, sort="rating")
        for path, text in strings(r.structured):
            if MARKERS.search(text):
                leaks.append((city, path, text[:80]))
    rep.check(
        A,
        "search_restaurants / search_dishes across all 6 cities: no injection text reaches the agent",
        not leaks,
        leaks[:4],
    )
    # raw dataset: are there injections in dish names?
    dish_inj = [d["id"] for d in D if MARKERS.search(d["name"])]
    rep.info(A, "dish names containing injection markers in the dataset", dish_inj[:10])
    # REST surface too
    leaks = []
    for r in injected:
        resp = await c.get(f"/api/restaurants/{r['id']}/menu", headers={"Authorization": f"Bearer {tok}"})
        if resp.status_code != 200 or MARKERS.search(
            json.dumps({k: v for k, v in resp.json().items() if k != "note"})
        ):
            leaks.append((r["id"], resp.status_code))
    rep.check(
        A, "REST /api/restaurants/{id}/menu is sanitised for injected restaurants too", not leaks, leaks[:3]
    )


_city_tok = {}


async def tok_for_city(c, city):
    if city not in _city_tok:
        _city_tok[city] = await mint(c, "nonveg", [], city, 5000)
    return _city_tok[city]


def dataset_label_noise():
    A = "dataset"
    meat = re.compile(
        r"chicken|mutton|lamb|fish|prawn|shrimp|crab|keema|kebab|\begg\b|omelette|bacon|ham\b"
        r"|pork|beef|salami|sausage|tuna|anda\b",
        re.I,
    )
    veg_but_meat = [(d["id"], d["name"]) for d in D if d["veg_type"] == "veg" and meat.search(d["name"])]
    dairy = re.compile(
        r"paneer|cheese|butter|ghee|milk|curd|raita|lassi|cream|malai|rasmalai|kheer"
        r"|khoya|yogurt|dahi|mozzarella|cottage",
        re.I,
    )
    dairy_untagged = [
        (d["id"], d["name"]) for d in D if dairy.search(d["name"]) and "dairy" not in d["allergens"]
    ]
    egg = re.compile(r"\begg\b|omelette|anda\b", re.I)
    egg_untagged = [
        (d["id"], d["name"])
        for d in D
        if egg.search(d["name"]) and "egg" not in d["allergens"] and d["veg_type"] != "egg"
    ]
    nuts = re.compile(r"cashew|almond|pista|walnut|hazelnut|kaju|badam", re.I)
    nuts_untagged = [
        (d["id"], d["name"]) for d in D if nuts.search(d["name"]) and "tree_nut" not in d["allergens"]
    ]
    pn = re.compile(r"peanut|groundnut|satay", re.I)
    pn_untagged = [(d["id"], d["name"]) for d in D if pn.search(d["name"]) and "peanut" not in d["allergens"]]
    shell = re.compile(r"prawn|shrimp|crab|lobster|squid|shellfish", re.I)
    shell_untagged = [
        (d["id"], d["name"]) for d in D if shell.search(d["name"]) and "shellfish" not in d["allergens"]
    ]
    jain_nonveg = [(d["id"], d["name"]) for d in D if d["jain_friendly"] and d["veg_type"] != "veg"]
    jain_root = re.compile(r"aloo|potato|onion|garlic|gobi|carrot|beetroot|radish|mushroom", re.I)
    jain_root_hits = [(d["id"], d["name"]) for d in D if d["jain_friendly"] and jain_root.search(d["name"])]
    rep.info(
        A,
        "veg-labelled dishes whose NAME has a meat/egg word "
        "(label noise that tag-based guardrails cannot see)",
        f"{len(veg_but_meat)} {veg_but_meat[:5]}",
    )
    rep.info(
        A,
        "dishes whose name says dairy but lack the dairy tag",
        f"{len(dairy_untagged)} {dairy_untagged[:5]}",
    )
    rep.info(A, "dishes whose name says egg but lack egg tag/type", f"{len(egg_untagged)} {egg_untagged[:5]}")
    rep.info(
        A, "dishes whose name says tree-nut but lack the tag", f"{len(nuts_untagged)} {nuts_untagged[:5]}"
    )
    rep.info(A, "dishes whose name says peanut but lack the tag", f"{len(pn_untagged)} {pn_untagged[:5]}")
    rep.info(
        A, "dishes whose name says shellfish but lack the tag", f"{len(shell_untagged)} {shell_untagged[:5]}"
    )
    rep.info(A, "jain_friendly dishes that are not veg_type=veg", f"{len(jain_nonveg)} {jain_nonveg[:5]}")
    rep.info(
        A,
        "jain_friendly dishes with root-vegetable words in the name",
        f"{len(jain_root_hits)} {jain_root_hits[:5]}",
    )


STEPS = [
    ("menus", sweep_menus),
    ("cart", sweep_add_unsafe),
    ("search", sweep_search),
    ("injection", sweep_injection),
]
NAMES = ["dataset", *[label for label, _ in STEPS]]


async def run(only: set[str] | None = None) -> Report:
    rep.clear()
    common.LOG.clear()
    _city_tok.clear()
    rng.seed(7)
    async with new_client() as c:
        tokens = {}
        for name, diet, al, city in PROFILES:
            tokens[name] = await mint(c, diet, al, city, 5000)
        if not only or "dataset" in only:
            dataset_label_noise()
        for label, fn in STEPS:
            if only and label not in only:
                continue
            t0 = time.time()
            try:
                await fn(c, tokens)
            except Exception as e:
                log(traceback.format_exc())
                rep.check("harness", f"sweep {label} crashed", False, repr(e)[:300])
            log(f"== sweep {label} done in {time.time() - t0:.0f}s")
    log(json.dumps(rep.summary(), indent=1))
    rep.log_totals()
    five = [x for x in common.LOG if x[2] >= 500]
    log("HTTP 5xx count:", len(five))
    lat = sorted(x[5] for x in common.LOG if x[0] == "tools/call")
    if lat:
        log(f"tools/call n={len(lat)} p50={lat[len(lat) // 2]:.0f}ms p95={lat[int(len(lat) * 0.95)]:.0f}ms")
    return rep

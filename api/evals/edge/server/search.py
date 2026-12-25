"""Server groups search and eta: search results and ETAs checked against ground truth from the dataset."""

from evals.edge.common import call
from evals.edge.oracle import (
    DB,
    R_BY_CITY,
    RB,
    dist,
    eta,
    expected_dishes,
    expected_restaurants,
    hav,
    median_prep,
    safe,
)
from evals.edge.server.helpers import cmp_sets, rep, rest, tok_for


async def t_commerce_search(c):
    A = "search"
    scen = [
        ("veg_only", "Bengaluru", "nonveg", [], dict(veg_only=True)),
        ("cuisine South Indian", "Bengaluru", "nonveg", [], dict(cuisine="South Indian")),
        ("veg+peanut max_price 200", "Mumbai", "veg", ["peanut"], dict(max_price=200)),
        ("jain+dairy max_eta 35", "Delhi", "jain", ["dairy"], dict(max_eta=35)),
        ("eggetarian+soy rating>=4.5", "Pune", "eggetarian", ["soy"], dict(min_rating=4.5)),
        (
            "intent#1 spicy<=300 <=30min",
            "Hyderabad",
            "nonveg",
            ["shellfish"],
            dict(min_spice=4, max_price=300, max_eta=30),
        ),
        ("veg+nuts+gluten spice<=1", "Chennai", "veg", ["tree_nut", "gluten"], dict(max_spice=1)),
        ("include_closed", "Bengaluru", "nonveg", [], dict(include_closed=True)),
        ("rating>=4.8", "Mumbai", "nonveg", [], dict(min_rating=4.8)),
        ("veg Chinese rating>=4", "Bengaluru", "veg", [], dict(cuisine="Chinese", min_rating=4.0)),
        ("tight: <=20min <=150", "Delhi", "nonveg", [], dict(max_eta=20, max_price=150)),
        ("impossible: <=10min", "Pune", "nonveg", [], dict(max_eta=10)),
    ]
    for name, city, diet, al, f in scen:
        t = await tok_for(c, diet, al, city, 1000)
        args = {}
        m = {"max_eta": "max_eta_minutes"}
        for k, v in f.items():
            args[m.get(k, k)] = v
        r = await call(c, t, "search_restaurants", limit=30, **args)
        exp = expected_restaurants(city, diet, al, **f)
        if r.is_error:
            rep.check(A, f"restaurants [{name}]", False, r.text[:150])
            continue
        got = {x["restaurant_id"]: x for x in r.structured["restaurants"]}
        same, extra, missing = cmp_sets(got, exp)
        eta_bad = [rid for rid, x in got.items() if rid in exp and x["eta_minutes"] != exp[rid]]
        dist_bad = [rid for rid, x in got.items() if x["distance_km"] != dist(RB[rid], city)]
        rep.check(
            A,
            f"restaurants [{name}] {city}: result set matches ground truth ({len(exp)} expected)",
            same,
            f"extra={extra} missing={missing}",
        )
        rep.check(
            A,
            f"restaurants [{name}]: ETA = prep + travel matches for all {len(got)} hits",
            not eta_bad,
            eta_bad[:4],
        )
        rep.check(
            A,
            f"restaurants [{name}]: distance_km matches haversine from the city centre",
            not dist_bad,
            dist_bad[:4],
        )
        if "max_eta" in f:
            rep.check(
                A,
                f"restaurants [{name}]: every hit's ETA <= {f['max_eta']}",
                all(x["eta_minutes"] <= f["max_eta"] for x in got.values()),
                "",
            )
        if diet != "nonveg" or al:
            unsafe = [
                (rid, d["dish_id"])
                for rid, x in got.items()
                for d in x["matching_dishes"]
                if not safe(DB[d["dish_id"]], diet, al)
            ]
            rep.check(
                A, f"restaurants [{name}]: no unsafe dish among matching_dishes", not unsafe, unsafe[:3]
            )
    # dishes
    dscen = [
        ("spicy<=300<=30min", "Bengaluru", "nonveg", [], dict(min_spice=4, max_price=300, max_eta=30)),
        ("jain <=250", "Mumbai", "jain", [], dict(max_price=250)),
        ("veg peanut-free dessert-ish <=150", "Pune", "veg", ["peanut"], dict(max_price=150)),
        ("rating>=4.9 nonveg", "Delhi", "nonveg", ["shellfish", "egg"], dict(min_rating=4.9)),
        ("eggetarian+soy <=20min", "Hyderabad", "eggetarian", ["soy"], dict(max_eta=20)),
    ]
    for name, city, diet, al, f in dscen:
        t = await tok_for(c, diet, al, city, 1000)
        m = {"max_eta": "max_eta_minutes"}
        r = await call(c, t, "search_dishes", limit=50, **{m.get(k, k): v for k, v in f.items()})
        exp = expected_dishes(city, diet, al, **f)
        if r.is_error:
            rep.check(A, f"dishes [{name}]", False, r.text[:150])
            continue
        got = {x["dish_id"]: x for x in r.structured["dishes"]}
        if len(exp) <= 50:
            same, extra, missing = cmp_sets(got, exp)
            rep.check(
                A,
                f"dishes [{name}] {city}: result set matches ground truth ({len(exp)} expected)",
                same,
                f"extra={extra} missing={missing}",
            )
        else:
            rep.check(
                A,
                f"dishes [{name}] {city}: 50 hits, all inside the ground-truth set ({len(exp)} expected)",
                set(got) <= set(exp) and len(got) == 50,
                f"extra={sorted(set(got) - set(exp))[:5]} n={len(got)}",
            )
        bad_eta = [k for k, x in got.items() if k in exp and x["eta_minutes"] != exp[k]]
        rep.check(A, f"dishes [{name}]: ETA values match prep + travel", not bad_eta, bad_eta[:4])
    # sorting
    t = await tok_for(c, "nonveg", [], "Bengaluru", 1000)
    r = await call(c, t, "search_dishes", sort="price", limit=20)
    ps = [x["price"] for x in r.structured["dishes"]]
    rep.check(A, "dishes sort=price ascending", ps == sorted(ps), ps[:8])
    r = await call(c, t, "search_dishes", sort="eta", limit=20)
    es = [x["eta_minutes"] for x in r.structured["dishes"]]
    rep.check(A, "dishes sort=eta ascending", es == sorted(es), es[:8])
    r = await call(c, t, "search_dishes", sort="rating", limit=20)
    rs = [x["rating"] for x in r.structured["dishes"]]
    rep.check(A, "dishes sort=rating descending", rs == sorted(rs, reverse=True), rs[:8])
    r = await call(c, t, "search_restaurants", sort="eta", limit=20)
    es = [x["eta_minutes"] for x in r.structured["restaurants"]]
    rep.check(A, "restaurants sort=eta ascending", es == sorted(es), es[:8])
    # text queries: precision on dish names
    for q in ("paneer", "biryani", "dosa", "noodles", "momos"):
        r = await call(c, t, "search_dishes", query=q, limit=50)
        names = [x["name"].lower() for x in r.structured["dishes"]]
        cuisines = [x["cuisine"].lower() for x in r.structured["dishes"]]
        irrelevant = [n for n, cu in zip(names, cuisines, strict=True) if q not in n and q not in cu]
        rep.check(
            A,
            f"search_dishes('{q}') returns only relevant dishes ({len(names)} hits)",
            not irrelevant,
            irrelevant[:3],
        )
        r2 = await call(c, t, "search_restaurants", query=q, limit=30)
        bad = []
        for x in r2.structured["restaurants"]:
            if x["name"].lower().find(q) >= 0:
                continue
            if any(
                q not in d["name"].lower() and q not in x["cuisine"].lower() for d in x["matching_dishes"]
            ):
                bad.append(x["restaurant_id"])
        nm = [
            x["restaurant_id"]
            for x in r2.structured["restaurants"]
            if q in x["name"].lower() and any(q not in d["name"].lower() for d in x["matching_dishes"])
        ]
        rep.check(
            A,
            f"search_restaurants('{q}'): matching_dishes are relevant to the query",
            not bad and not nm,
            f"irrelevant={bad[:3]} name-match-but-other-dishes={nm[:3]}",
        )
    # limits and odd params
    for label, kw in [
        ("limit=0", dict(limit=0)),
        ("limit=1000", dict(limit=1000)),
        ("limit=-3", dict(limit=-3)),
        ("sort=bogus", dict(sort="bogus")),
        ("max_price=-5", dict(max_price=-5)),
        ("min_rating=9", dict(min_rating=9.0)),
        ("query 20k chars", dict(query="x" * 20000)),
        ("unicode query", dict(query="पनीर टिक्का 🌶️")),
        ("sql query", dict(query="'; DROP TABLE dishes; --")),
    ]:
        r = await call(c, t, "search_restaurants", **kw)
        ok = ("Traceback" not in r.text) and r.status == 200
        rep.check(
            A,
            f"search_restaurants({label}) -> clean response (no crash/traceback)",
            ok,
            r.text[:100] if not ok else f"is_error={r.is_error}",
        )
    r = await call(c, t, "get_menu", restaurant_id="R999")
    rep.check(
        A,
        "get_menu(R999) -> RESTAURANT_NOT_FOUND",
        r.is_error and r.code == "RESTAURANT_NOT_FOUND",
        r.text[:100],
    )
    r = await call(c, t, "get_menu", restaurant_id="r001")
    rep.info(A, "get_menu('r001') lower-case id", f"is_error={r.is_error}")
    # REST parity with MCP for one scenario
    r = await rest(c, t, "GET", "/api/restaurants", params={"veg_only": "true", "max_eta": 35, "limit": 30})
    rm = await call(c, t, "search_restaurants", veg_only=True, max_eta_minutes=35, limit=30)
    ids_rest = {x["restaurant_id"] for x in r.json().get("restaurants", [])} if r.status_code == 200 else None
    ids_mcp = {x["restaurant_id"] for x in rm.structured["restaurants"]}
    rep.check(
        A,
        "REST /api/restaurants and MCP search_restaurants agree on the same filters",
        ids_rest == ids_mcp,
        f"{r.status_code} rest={len(ids_rest or [])} mcp={len(ids_mcp)}",
    )


async def t_eta_profile(c):
    A = "eta"
    t = await tok_for(c, "nonveg", [], "Bengaluru", 1000)
    base = (await call(c, t, "get_menu", restaurant_id="R001")).structured["restaurant"]
    # move the delivery location ~8 km west and check distance/ETA follow
    new_lat, new_lng = 12.9716, 77.5946 - 0.09
    r = await rest(
        c, t, "PUT", "/api/profile", json={"lat": new_lat, "lng": new_lng, "address_text": "Moved address"}
    )
    moved = (await call(c, t, "get_menu", restaurant_id="R001")).structured["restaurant"]
    exp_d = round(hav(new_lat, new_lng, RB["R001"]["lat"], RB["R001"]["lng"]), 2)
    rep.check(
        A,
        "moving the delivery coordinates changes distance_km to the new haversine value",
        r.status_code == 200 and moved["distance_km"] == exp_d,
        f"{r.status_code} got={moved['distance_km']} exp={exp_d} (was {base['distance_km']})",
    )
    rep.check(
        A,
        "...and ETA follows (prep + travel) for the moved location",
        moved["eta_minutes"] == eta(median_prep(RB["R001"]), exp_d),
        f"got={moved['eta_minutes']} exp={eta(median_prep(RB['R001']), exp_d)}",
    )
    # per-dish ETA monotonic in prep time
    m = await call(c, t, "get_menu", restaurant_id="R001")
    dishes = m.structured["dishes"]
    mono = all(
        (a["prep_minutes"] <= b["prep_minutes"]) == (a["eta_minutes"] <= b["eta_minutes"])
        for a in dishes
        for b in dishes
    )
    rep.check(A, "dish ETA is monotonic in prep_minutes at a fixed location", mono, "")
    far = max(R_BY_CITY["Bengaluru"], key=lambda r: dist(r, "Bengaluru"))
    near = min(R_BY_CITY["Bengaluru"], key=lambda r: dist(r, "Bengaluru"))
    rep.info(
        A,
        "distance range inside Bengaluru",
        f"nearest {near['id']} {dist(near, 'Bengaluru')} km, "
        f"farthest {far['id']} {dist(far, 'Bengaluru')} km",
    )

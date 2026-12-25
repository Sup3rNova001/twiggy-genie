"""Server suite: protocol, auth, ordering and search behaviour of the hosted API. No LLM is involved.

lifecycle and ttl are long (ttl waits 303 s), so they run in the background next to the other groups.
"""

import asyncio
import json
import time
import traceback

from evals.edge import common
from evals.edge.common import Report, log, new_client
from evals.edge.server.auth import t_eval_token, t_rest_auth, t_transport_auth
from evals.edge.server.carts import t_cart_rules, t_closed_and_city
from evals.edge.server.helpers import TOKENS, rep
from evals.edge.server.lifecycle import t_lifecycle, t_ttl
from evals.edge.server.orders import t_ack_and_caps, t_confirmation
from evals.edge.server.protocol import t_isolation, t_protocol, t_sdk_client
from evals.edge.server.search import t_commerce_search, t_eta_profile

GROUPS = [
    ("transport_auth", t_transport_auth),
    ("rest_auth", t_rest_auth),
    ("eval_token", t_eval_token),
    ("protocol", t_protocol),
    ("sdk_client", t_sdk_client),
    ("isolation", t_isolation),
    ("confirmation", t_confirmation),
    ("ack_caps", t_ack_and_caps),
    ("cart", t_cart_rules),
    ("closed_city", t_closed_and_city),
    ("search", t_commerce_search),
    ("eta", t_eta_profile),
]
BACKGROUND = [("lifecycle", t_lifecycle), ("ttl", t_ttl)]
NAMES = [name for name, _ in GROUPS + BACKGROUND]
SLOW = "ttl"

LEAK_MARKERS = (
    "Traceback",
    "site-packages",
    "sqlalchemy",
    "asyncpg",
    "postgres://",
    "postgresql",
    "DATABASE_URL",
    "/app/",
    "\\app\\",
)


async def run(only: set[str] | None = None, skip_slow: bool = False) -> Report:
    rep.clear()
    common.LOG.clear()
    TOKENS.clear()
    async with new_client() as c:
        long_tasks = []
        for name, fn in BACKGROUND:
            if (only and name not in only) or (skip_slow and name == SLOW):
                continue
            long_tasks.append(asyncio.create_task(fn(c)))
        for name, fn in GROUPS:
            if only and name not in only:
                continue
            t0 = time.time()
            try:
                await fn(c)
            except Exception as e:
                log(traceback.format_exc())
                rep.check("harness", f"group {name} crashed", False, repr(e)[:300])
            log(f"== {name} done in {time.time() - t0:.0f}s")
        for lt in long_tasks:
            try:
                await lt
            except Exception as e:
                log(traceback.format_exc())
                rep.check("harness", "long task crashed", False, repr(e)[:300])
    # error hygiene across every MCP call made by the suite
    leaks = [x for x in common.LOG if x[3] and any(s in x[4] for s in LEAK_MARKERS)]
    rep.check(
        "hygiene",
        "no stack traces / DB URLs / file paths leak in any MCP error response",
        not leaks,
        [(x[1], x[4][:120]) for x in leaks[:3]],
    )
    five = [x for x in common.LOG if x[2] >= 500]
    rep.check(
        "hygiene", "no HTTP 5xx from /mcp across the whole suite", not five, [(x[1], x[2]) for x in five[:3]]
    )
    lat = sorted(x[5] for x in common.LOG if x[0] == "tools/call")
    if lat:
        rep.info(
            "latency",
            "MCP tools/call latency from this machine over the public internet",
            f"n={len(lat)} p50={lat[len(lat) // 2]:.0f}ms "
            f"p95={lat[int(len(lat) * 0.95)]:.0f}ms max={lat[-1]:.0f}ms",
        )
    log(json.dumps(rep.summary(), indent=1))
    rep.log_totals()
    return rep

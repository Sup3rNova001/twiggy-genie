"""Order-status simulator.

Status is *derived* from `placed_at` + stage offsets (in simulated minutes) so it is deterministic
and survives
restarts / free-tier sleeps. A background loop persists transitions; SSE endpoints poll `derive()`
to push them.
"""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.models import Order

log = logging.getLogger(__name__)

LIFECYCLE = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
CANCELLABLE = {"PLACED", "ACCEPTED"}


def as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def stage_offsets(order: Order) -> list[tuple[str, float]]:
    """Simulated minutes after placement at which each stage is reached."""
    out_for_delivery = 2 + order.prep_minutes
    return [
        ("PLACED", 0.0),
        ("ACCEPTED", 1.0),
        ("PREPARING", 2.0),
        ("OUT_FOR_DELIVERY", float(out_for_delivery)),
        ("DELIVERED", float(max(order.eta_minutes, out_for_delivery + 1))),
    ]


def _real(sim_minutes: float) -> timedelta:
    return timedelta(seconds=sim_minutes * 60 / max(get_settings().sim_speed, 0.01))


def derive(order: Order, now: datetime | None = None) -> tuple[str, list[dict], int]:
    """Returns (status, timeline, simulated minutes remaining)."""
    now = now or datetime.now(UTC)
    placed = as_utc(order.placed_at)
    timeline = [
        {"status": status, "at": placed + _real(offset), "reached": placed + _real(offset) <= now}
        for status, offset in stage_offsets(order)
    ]
    if order.status == "CANCELLED":
        cancelled_at = as_utc(order.cancelled_at) if order.cancelled_at else now
        timeline = [t for t in timeline if t["at"] <= cancelled_at]
        timeline.append({"status": "CANCELLED", "at": cancelled_at, "reached": True})
        return "CANCELLED", timeline, 0
    status = [t for t in timeline if t["reached"]][-1]["status"]
    delivered_at = timeline[-1]["at"]
    remaining_real = max((delivered_at - now).total_seconds(), 0)
    remaining_sim = int(round(remaining_real * get_settings().sim_speed / 60))
    return status, timeline, remaining_sim


async def _tick() -> None:
    async with SessionLocal() as session:
        active = (
            (await session.scalars(select(Order).where(Order.status.notin_(["DELIVERED", "CANCELLED"]))))
            .unique()
            .all()
        )
        changed = 0
        for order in active:
            status, _, _ = derive(order)
            if status != order.status:
                order.status = status
                changed += 1
        if changed:
            await session.commit()


async def run_forever(interval_seconds: float = 3.0) -> None:
    while True:
        try:
            await _tick()
        except Exception:  # keep the simulator alive across transient DB errors
            log.exception("order simulator tick failed")
        await asyncio.sleep(interval_seconds)


@contextlib.asynccontextmanager
async def running():
    task = asyncio.create_task(run_forever())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

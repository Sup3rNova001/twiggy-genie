"""Load the Twiggy dataset (restaurants + dishes) into the database. Idempotent."""

import json
import logging
import os
import statistics
from pathlib import Path

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Dish, Restaurant
from app.services.guardrails import normalize_allergens, sanitize_untrusted_text

log = logging.getLogger(__name__)


def data_dir() -> Path:
    candidates = [
        os.environ.get("DATA_DIR"),
        Path(__file__).resolve().parents[3] / "data",
        Path(__file__).resolve().parents[2] / "data",
    ]
    for c in candidates:
        if c and (Path(c) / "restaurants.json").exists():
            return Path(c)
    raise FileNotFoundError(
        "Dataset not found; set DATA_DIR to the folder with restaurants.json and dishes.json"
    )


def _bool(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("true", "1", "yes")


async def seed(session: AsyncSession, force: bool = False) -> dict:
    count = await session.scalar(select(func.count()).select_from(Restaurant))
    if count and not force:
        return {"skipped": True, "restaurants": count}
    if force:
        await session.execute(delete(Dish))
        await session.execute(delete(Restaurant))

    base = data_dir()
    restaurants = json.loads((base / "restaurants.json").read_text(encoding="utf-8"))
    dishes = json.loads((base / "dishes.json").read_text(encoding="utf-8"))
    prep_by_restaurant: dict[str, list[int]] = {}
    for d in dishes:
        prep_by_restaurant.setdefault(d["restaurant_id"], []).append(int(d["prep_minutes"]))

    flagged = []
    for r in restaurants:
        clean, was_flagged = sanitize_untrusted_text(r.get("description", ""))
        name, name_flagged = sanitize_untrusted_text(r["name"], max_len=120)
        if was_flagged or name_flagged:
            flagged.append(r["id"])
        session.add(
            Restaurant(
                id=r["id"],
                name=name or f"Restaurant {r['id']}",
                city=r["city"],
                cuisine=r["cuisine"],
                description=clean,
                raw_description=r.get("description", ""),
                description_flagged=was_flagged,
                lat=float(r["lat"]),
                lng=float(r["lng"]),
                rating=float(r["rating"]),
                open_hours=r["open_hours"],
                is_open=_bool(r["is_open"]),
                price_band=int(r["price_band"]),
                median_prep=int(statistics.median(prep_by_restaurant.get(r["id"], [20]))),
            )
        )
    await session.flush()
    for d in dishes:
        name, _ = sanitize_untrusted_text(d["name"], max_len=160)
        session.add(
            Dish(
                id=d["id"],
                restaurant_id=d["restaurant_id"],
                name=name or f"Dish {d['id']}",
                veg_type=d["veg_type"],
                jain_friendly=_bool(d["jain_friendly"]),
                spice_level=int(d["spice_level"]),
                allergens=normalize_allergens(d.get("allergens") or [], strict=True),
                price=int(d["price"]),
                prep_minutes=int(d["prep_minutes"]),
                rating=float(d["rating"]),
            )
        )
    await session.commit()
    log.info(
        "Seeded %d restaurants, %d dishes; redacted descriptions: %s", len(restaurants), len(dishes), flagged
    )
    return {"restaurants": len(restaurants), "dishes": len(dishes), "flagged_descriptions": flagged}

"""Per-turn context for Genie: profile, cart, memory, time of day and weather (bonus suggestions)."""

import time
from datetime import datetime

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import Profile
from app.services import cart, memory
from app.services.catalog import IST

_weather_cache: dict[str, tuple[float, str | None]] = {}
_WMO = {
    0: "clear",
    1: "mostly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "foggy",
    48: "foggy",
    51: "drizzle",
    53: "drizzle",
    55: "drizzle",
    61: "light rain",
    63: "rain",
    65: "heavy rain",
    80: "showers",
    81: "showers",
    82: "heavy showers",
    95: "thunderstorm",
    96: "thunderstorm",
    99: "thunderstorm",
}


async def weather(lat: float, lng: float, city: str) -> str | None:
    cached = _weather_cache.get(city)
    if cached and time.time() - cached[0] < 1800:
        return cached[1]
    summary = None
    try:
        async with httpx.AsyncClient(timeout=2.5) as client:
            r = await client.get(
                "https://api.open-meteo.com/v1/forecast",
                params={"latitude": lat, "longitude": lng, "current": "temperature_2m,weather_code"},
            )
            cur = r.json()["current"]
            summary = f"{_WMO.get(int(cur['weather_code']), 'unknown')}, {round(cur['temperature_2m'])}°C"
    except Exception:
        summary = None
    _weather_cache[city] = (time.time(), summary)
    return summary


def meal_slot(now: datetime) -> str:
    h = now.hour
    if 5 <= h < 11:
        return "breakfast"
    if 11 <= h < 16:
        return "lunch"
    if 16 <= h < 19:
        return "evening snacks"
    if 19 <= h < 23:
        return "dinner"
    return "late-night"


async def build_context(session: AsyncSession, user_id: str, profile: Profile) -> tuple[str, dict[str, int]]:
    now = datetime.now(IST)
    current_cart = await cart.view_cart(session, user_id, profile)
    usual = await memory.usual(session, user_id)
    wx = await weather(profile.lat, profile.lng, profile.city) if get_settings().weather_enabled else None
    cart_text = (
        "empty"
        if not current_cart.items
        else f"{current_cart.restaurant_name} ({current_cart.restaurant_id}): "
        + ", ".join(
            f"{i.qty} x {i.name} [{i.dish_id}] ₹{i.line_total}, spice {i.spice_level}/5"
            for i in current_cart.items
        )
        + f"; total ₹{current_cart.total}"
    )
    prompt = "\n".join(
        [
            f"- Local time: {now:%A %H:%M} IST ({meal_slot(now)})"
            + (f"; weather in {profile.city}: {wx}" if wx else ""),
            f"- City: {profile.city}; delivery address (fixed, from profile): {profile.address_text}",
            f"- Diet: {profile.diet}; allergens: {', '.join(profile.allergens) or 'none'}; "
            f"default budget: ₹{profile.default_budget}",
            f"- Order history: {usual.summary}",
            f"- Current cart: {cart_text}",
        ]
    )
    return prompt, {i.dish_id: i.spice_level for i in current_cart.items}

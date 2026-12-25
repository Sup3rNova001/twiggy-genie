"""Reject tool arguments a schema does not declare, instead of silently dropping them.

Pydantic ignores extra keys, so `add_to_cart(quantity=3)` used to add one dish while the caller believed it
had asked for three. The advertised schemas stay untouched; the server runs this check before the call.
"""

import difflib
from typing import Any

# Names LLM clients commonly guess, mapped to the real argument so the error tells them how to fix the call.
SYNONYMS = {
    "quantity": "qty",
    "count": "qty",
    "amount": "qty",
    "budget": "max_total",
    "max_budget": "max_total",
    "total_limit": "max_total",
    "max_eta": "max_eta_minutes",
    "eta": "max_eta_minutes",
    "allergens": "avoid_allergens",
    "item_id": "dish_id",
    "dishid": "dish_id",
    "restaurant": "restaurant_id",
    "orderid": "order_id",
}


def _suggest(key: str, allowed: set[str]) -> str | None:
    alias = SYNONYMS.get(key.lower())
    if alias in allowed:
        return alias
    close = difflib.get_close_matches(key.lower(), allowed, n=1, cutoff=0.5)
    return close[0] if close else None


def unknown_argument_error(tool: str, arguments: dict[str, Any] | None, schema: dict[str, Any]) -> str | None:
    """An UNKNOWN_ARGUMENT message naming each stray key and the closest valid one, else None."""
    allowed = set(schema.get("properties", {}))
    unknown = sorted(set(arguments or {}) - allowed)
    if not unknown:
        return None
    named = []
    for key in unknown:
        hint = _suggest(key, allowed)
        named.append(f"'{key}' (did you mean '{hint}'?)" if hint else f"'{key}'")
    valid = ", ".join(sorted(allowed)) or "none"
    return f"UNKNOWN_ARGUMENT: {tool} does not accept {', '.join(named)}. Valid arguments: {valid}."

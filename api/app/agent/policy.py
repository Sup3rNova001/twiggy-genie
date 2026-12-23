"""Recognise explicit consent and carry order restrictions across model calls."""

import re
from typing import TypedDict

from app.core.errors import DomainError
from app.services.guardrails import ALLERGEN_ALIASES, normalize_allergens, normalize_diet, stricter_diet

_YES = r"yes|yeah|yea|yep|yup|ok|okay|sure|haan|haa|han|haanji|haan ji|ji haan|theek hai|thik hai"
_PLACE = (
    r"confirm|confirmed|go ahead|go for it|place it|place (?:the )?order|order it|do it|proceed|"
    r"(?:order )?kar ?do|mangwa do|bhej do"
)
_CONSENT = re.compile(
    rf"(?:(?:{_YES})(?: please)?(?: (?:{_PLACE}))?|(?:please )?(?:{_PLACE})|please do)(?: please)?"
)
_RUPEES = r"(?:₹\s*|rs\.? ?|inr )?([0-9]{1,3}(?:,[0-9]{2})*,[0-9]{3}|[0-9]{1,7})"
_AMOUNT = re.compile(rf"(?:yes,? )?confirm {_RUPEES}")
_BUDGET = re.compile(
    rf"\b(?:under|below|within|up to|at most|no more than|max(?:imum)?|budget(?: of| is)?)\b:?\s*{_RUPEES}"
    r"(?!\w|[.,]\d)(?!\s*(?:min(?:ute)?s?|hours?|hrs?|km|stars?|each|per\b|people|items?)\b)"
)
_DIET = re.compile(
    r"(?:^|[,;:] ?|\b(?:i am|i'm|strictly|only|a|an|make it|want|order|get me|something|anything|"
    r"light|spicy|quick) )"
    r"(jain|veg|vegetarian|eggetarian)\b"
)
_DIET_ONLY = re.compile(r"(?<!non[ -])\b(jain|veg|vegetarian|eggetarian) only\b")
_ALLERGEN = r"\b(?:" + "|".join(map(re.escape, ALLERGEN_ALIASES)) + r")\b"
_ALLERGEN_LIST = rf"{_ALLERGEN}(?:(?:, ?(?:(?:and|or) )?| and | or | ?[&/] ?){_ALLERGEN})*"
_EXCLUSIONS = re.compile(
    rf"\b(?:no|without|avoid|allergic to|allerg(?:y|ies) to) ({_ALLERGEN_LIST})"
    rf"|({_ALLERGEN_LIST})[ -](?:free|allergy|allergies|intolerance)\b"
)
_DEADLINE = re.compile(r"\b(?:in|within|under|at most|no more than) (\d{1,3}) ?min(?:ute)?s?\b")
_QUANTITY_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


def _normalise(text: str) -> str:
    return " ".join(text.lower().replace("’", "'").split()).rstrip("!.")


def requested_quantity(text: str) -> int | None:
    match = re.fullmatch(
        r"(?:please )?(?:make (?:it|that)|change (?:it|that) to) "
        r"(\d{1,4}|one|two|three|four|five)(?: please)?",
        _normalise(text),
    )
    if not match:
        return None
    return int(match[1]) if match[1].isdigit() else _QUANTITY_WORDS[match[1]]


def opening_question(text: str) -> str | None:
    """Handle clear missing referents without guessing a dish or calling a tool."""
    request = _normalise(text)
    if re.fullmatch(
        r"(?:please )?(?:(?:order|get|find|suggest|bring)(?: me)? )?"
        r"(?:food|something|anything|some food)(?: (?:nice|good|tasty|delicious|to eat))?(?: please)?",
        request,
    ):
        return "What sounds good right now: something spicy, a light meal or a dessert?"
    return None


def is_affirmative(text: str) -> bool:
    return _CONSENT.fullmatch(_normalise(text).replace(", ", " ")) is not None


def confirmation_amount(text: str) -> int | None:
    match = _AMOUNT.fullmatch(_normalise(text))
    return int(match[1].replace(",", "")) if match else None


def confirms_cancellation(text: str, order_id: str) -> bool:
    """A checkout yes cannot also authorise cancelling a different order."""
    match = re.fullmatch(r"(?:please )?cancel (?:order )?(ord-[a-f0-9]{8})", _normalise(text))
    return bool(match and match[1] == order_id.lower())


class OrderLimits(TypedDict, total=False):
    diet: str
    avoid_allergens: list[str]
    max_total: int
    max_eta_minutes: int
    min_spice: int
    max_spice: int


def _tighten(limits: OrderLimits, diet: str | None, avoid: list[str] | None, cap: int | None) -> OrderLimits:
    updated = limits.copy()
    if diet is not None and not isinstance(diet, str):
        raise DomainError("INVALID_DIET", "The requested diet must be a string.")
    if avoid is not None and not isinstance(avoid, list):
        raise DomainError("INVALID_ALLERGEN", "Provide a list of allergens.")
    if diet is not None:
        updated["diet"] = stricter_diet(limits.get("diet"), normalize_diet(diet))
    if avoid:
        updated["avoid_allergens"] = normalize_allergens([*limits.get("avoid_allergens", []), *avoid])
    if cap is not None:
        if type(cap) is not int or cap < 0:
            raise DomainError("INVALID_BUDGET", "Provide a non-negative whole rupee limit.")
        updated["max_total"] = min(cap, limits.get("max_total", cap))
    return updated


def message_limits(limits: OrderLimits, text: str, cart_spice: dict[str, int]) -> OrderLimits:
    """Capture common explicit limits before the model can omit them on a follow-up."""
    request = _normalise(text)
    caps = [int(n.replace(",", "")) for n in _BUDGET.findall(request)]
    caps.extend(int(n.replace(",", "")) for n in re.findall(rf"{_RUPEES} ke andar\b", request))
    avoid = [
        allergen
        for exclusion, free in _EXCLUSIONS.findall(request)
        for allergen in re.findall(_ALLERGEN, exclusion or free)
    ]
    diets = [normalize_diet(d) for d in _DIET.findall(request) + _DIET_ONLY.findall(request)]
    if re.search(r"\b(?:no meat|meat[- ]free|no non[- ]?veg)\b", request):
        diets.append("veg")
    updated = _tighten(limits, stricter_diet(*diets) if diets else None, avoid, min(caps, default=None))
    for deadline in _DEADLINE.findall(request):
        updated["max_eta_minutes"] = min(int(deadline), updated.get("max_eta_minutes", int(deadline)))
    if re.search(r"\b(?:(?:no|zero) spice|(?:no|nothing|anything but|not at all|avoid) spicy)\b", request):
        updated.pop("min_spice", None)
        updated["max_spice"] = 0
    elif re.search(r"\b(?:less spicy|milder)\b", request):
        updated.pop("min_spice", None)
        updated["max_spice"] = max(0, next(iter(cart_spice.values())) - 1) if len(cart_spice) == 1 else 2
    elif re.search(r"\b(?:not (?:too |very )?spicy|non[- ]?spicy|mild)\b", request):
        updated.pop("min_spice", None)
        updated["max_spice"] = 2
    elif re.search(r"\bspicy\b", request):
        updated.pop("max_spice", None)
        updated["min_spice"] = 4
    return updated


def apply_limits(limits: OrderLimits, name: str, args: dict) -> OrderLimits:
    """Carry restrictions through tool calls, including retries and quantity edits."""
    search = name in {"search_dishes", "search_restaurants", "get_menu"}
    if not search and name not in {"add_to_cart", "update_cart_item", "preview_order"}:
        return limits
    updated = _tighten(limits, args.get("diet"), args.get("avoid_allergens"), args.get("max_total"))
    if args.get("veg_only"):
        updated["diet"] = stricter_diet(updated.get("diet"), "veg")
    for key, value in updated.items():
        if name == "update_cart_item" and key in {"min_spice", "max_spice", "max_eta_minutes"}:
            continue
        if name == "get_menu" and key == "max_eta_minutes":
            continue
        args[key] = value
    if search and "max_total" in updated:
        cap = args.pop("max_total")
        price = args.get("max_price")
        if price is None or (type(price) is int and price > cap):
            args["max_price"] = cap
    return updated

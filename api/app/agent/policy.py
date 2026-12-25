"""Recognise explicit consent and carry order restrictions across model calls."""

import re
from collections.abc import Iterable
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


_VAGUE_CORE = frozenset(
    "food foods something anything whatever hungry starving starved feed surprise recommend suggest "
    "recommendation recommendations suggestion suggestions eat khana khaana kuch kuchh "
    "bhookh bhook bhukh khilao khila khilado mangwao mangwa mangao कुछ खाना भूख खिलाओ".split()
)
_VAGUE_FILLER = frozenset(
    "please pls plz yaar bhai bro na ji hi hello hey ok okay just now right can could you u i me my mujhe "
    "mere liye ko do de dena dedo karo kar kardo to a an the some any bhi koi is are am i'm im i'd i'll want "
    "wanna need like would will get order find bring give show lagi lag gayi hai ho hain nice good tasty "
    "delicious yummy great special accha acha badhiya mast zabardast what what's whats should have available "
    "here today tonight for".split()
)
_VAGUE_PHRASES = re.compile(
    r"what(?:'s| is)? (?:good|nice|tasty|available|on the menu)(?: (?:today|tonight|here|now))?"
    r"|what (?:do you|can you) (?:recommend|suggest|have)(?: (?:today|tonight|now))?"
    r"|what (?:should|can) i (?:eat|order|have|get)(?: (?:today|tonight|now))?"
    r"|kya (?:khaun|khau|khayen|khaye|order karun|mangwaun|milega|hai)(?: aaj)?"
)
_HINGLISH = frozenset(
    (
        "kuch kuchh khilao khila khilado khana khaana bhookh bhook bhukh mangwao mangwa mangao mujhe mere "
        "chahiye yaar bhai karo kardo dena dedo accha acha haan haanji nahi nahin theek thik aaj abhi kya "
        "hai lagi"
    ).split()
)
VAGUE_QUESTION = "What sounds good right now: something spicy, a light meal or a dessert?"
VAGUE_QUESTION_HINGLISH = "Abhi kya mood hai: kuch spicy, halka khana ya koi meetha?"
_AMOUNT_IN_REPLY = re.compile(r"(?:₹|\brs\.?|\binr\b)\s?(\d[\d,]*)", re.IGNORECASE)
MIN_CHECKED_AMOUNT = 20  # smaller figures are things like "₹0 delivery", not invented menu prices


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[\s,.!?;:()\"]+", _normalise(text)) if w]


def is_hinglish(text: str) -> bool:
    return any(w in _HINGLISH for w in _words(text))


def vague_question(text: str) -> str:
    return VAGUE_QUESTION_HINGLISH if is_hinglish(text) else VAGUE_QUESTION


def is_vague_request(text: str) -> bool:
    """True when the message names no dish, cuisine, restaurant, mood, limit or meal to search for."""
    words = _words(text)
    if not words:
        return False
    if _VAGUE_PHRASES.fullmatch(" ".join(words)):
        return True
    return any(w in _VAGUE_CORE for w in words) and all(w in _VAGUE_CORE or w in _VAGUE_FILLER for w in words)


def opening_question(text: str) -> str | None:
    """Handle clear missing referents without guessing a dish or calling a tool."""
    return vague_question(text) if is_vague_request(text) else None


def ungrounded_amounts(reply: str, sources: Iterable[str]) -> list[int]:
    """Rupee amounts quoted in a reply that appear in none of the texts the model was given."""
    known = {int(n.replace(",", "")) for text in sources for n in re.findall(r"\d[\d,]*", text)}
    quoted = {int(n.replace(",", "")) for n in _AMOUNT_IN_REPLY.findall(reply)}
    return sorted(a for a in quoted if a >= MIN_CHECKED_AMOUNT and a not in known)


def is_affirmative(text: str) -> bool:
    return _CONSENT.fullmatch(_normalise(text).replace(", ", " ")) is not None


def confirmation_amount(text: str) -> int | None:
    match = _AMOUNT.fullmatch(_normalise(text))
    return int(match[1].replace(",", "")) if match else None


def confirms_cancellation(text: str, order_id: str) -> bool:
    """A checkout yes cannot also authorise cancelling a different order."""
    match = re.fullmatch(r"(?:please )?cancel (?:order )?(ord-[a-f0-9]{8})", _normalise(text))
    return bool(match and match[1] == order_id.lower())


ORDER_ID = re.compile(r"ORD-[A-F0-9]{8}", re.IGNORECASE)
_CANCEL_NOUN = r"cancel(?: it| the order| my order| that| this)?(?: kar ?do)?"
_CANCEL_CONSENT = re.compile(
    rf"(?:(?:{_YES})(?: please)?|please)(?: (?:go ahead|do it|confirm|{_CANCEL_NOUN}))?(?: please)?"
    rf"|(?:please )?(?:go ahead|do it|confirm|{_CANCEL_NOUN})(?: please)?"
)


def confirms_pending_cancel(text: str) -> bool:
    """A yes to 'Cancel order X?'. 'order it' and the like are deliberately not accepted here."""
    return _CANCEL_CONSENT.fullmatch(_normalise(text).replace(", ", " ")) is not None


_ASKS_TO_PLACE = re.compile(
    r"\b(?:place|confirm|finali[sz]e|submit|send|complete)\b (?:the |this |your |that |my |an? )?(?:\w+ )?"
    r"(?:order|checkout)\b"
    r"|\b(?:place|order|confirm) it\b"
    r"|\bgo ahead (?:and|with) (?:the |this |your |that )?(?:place|order|confirm|checkout|payment)"
    r"|\bproceed (?:with|to) (?:the |this |your )?(?:order|checkout|payment)\b",
    re.IGNORECASE,
)
_TELLS_TO_REPLY = re.compile(
    r"\b(?:reply|say|type|respond|answer|send)\b[^.?!\n]{0,25}\b(?:yes|confirm)\b[^.?!\n]{0,40}"
    r"\b(?:confirm|order|place|checkout)\b"
    r"|\b(?:reply|say|type|respond|answer|send)\b[^.?!\n]{0,25}\bconfirm\b",
    re.IGNORECASE,
)


def is_question(text: str) -> bool:
    return "?" in text.strip()[-160:]


def asks_to_place(reply: str) -> bool:
    """True when a reply invites the user to say yes to placing the order (a statement does not)."""
    if _TELLS_TO_REPLY.search(reply):
        return True
    sentences = re.split(r"(?<=[.!?])\s+|\n+", reply)
    return any(s.rstrip().endswith("?") and _ASKS_TO_PLACE.search(s) for s in sentences)


class OrderLimits(TypedDict, total=False):
    diet: str
    avoid_allergens: list[str]
    max_total: int
    max_eta_minutes: int
    min_spice: int
    max_spice: int


def _valid_cap(cap: object) -> int:
    if type(cap) is not int or cap < 0:
        raise DomainError("INVALID_BUDGET", "Provide a non-negative whole rupee limit.")
    return cap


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
        updated["max_total"] = min(_valid_cap(cap), limits.get("max_total", cap))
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
    """Carry restrictions through tool calls, including retries and quantity edits.

    Diet and allergen tightening from the model is kept (it can only make the order safer). A rupee cap
    the model supplies applies to that call only: a number it read from a dish name or a quantity must not
    become the user's lasting budget. Only a cap the user typed is sticky (see message_limits).
    """
    search = name in {"search_dishes", "search_restaurants", "get_menu"}
    if not search and name not in {
        "add_to_cart",
        "update_cart_item",
        "preview_order",
        "add_to_group_order",
        "preview_group_order",
    }:
        return limits
    updated = _tighten(limits, args.get("diet"), args.get("avoid_allergens"), None)
    if args.get("veg_only"):
        updated["diet"] = stricter_diet(updated.get("diet"), "veg")
    effective = updated.copy()
    if (model_cap := args.get("max_total")) is not None:
        effective["max_total"] = min(_valid_cap(model_cap), updated.get("max_total", model_cap))
    for key, value in effective.items():
        if name == "update_cart_item" and key in {"min_spice", "max_spice", "max_eta_minutes"}:
            continue
        if name in {"get_menu", "add_to_group_order"} and key == "max_eta_minutes":
            continue
        args[key] = value
    if search and "max_total" in effective:
        cap = args.pop("max_total")
        price = args.get("max_price")
        if price is None or (type(price) is int and price > cap):
            args["max_price"] = cap
    return updated

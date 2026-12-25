"""Hard safety rules enforced in code for every caller (REST, MCP, Genie).

The LLM never gets to decide whether a dish is safe: these functions do.
"""

import re
from collections.abc import Iterable

from app.core.errors import DomainError

DIETS = ("nonveg", "eggetarian", "veg", "jain")
DIET_STRICTNESS = {d: i for i, d in enumerate(DIETS)}
DIET_ALIASES = {
    "nonveg": "nonveg",
    "non-veg": "nonveg",
    "non veg": "nonveg",
    "non_veg": "nonveg",
    "non-vegetarian": "nonveg",
    "non vegetarian": "nonveg",
    "nonvegetarian": "nonveg",
    "omnivore": "nonveg",
    "veg": "veg",
    "vegetarian": "veg",
    "eggetarian": "eggetarian",
    "egg": "eggetarian",
    "jain": "jain",
}
ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")
# Values are the tags we store. Tags outside ALLERGENS (fish, sesame, mustard) are not in the dish data, so
# they are matched against dish names instead (see allergen_violations).
ALLERGEN_ALIASES: dict[str, tuple[str, ...]] = {
    "dairy": ("dairy",),
    "milk": ("dairy",),
    "lactose": ("dairy",),
    "paneer": ("dairy",),
    "egg": ("egg",),
    "eggs": ("egg",),
    "gluten": ("gluten",),
    "wheat": ("gluten",),
    "peanut": ("peanut",),
    "peanuts": ("peanut",),
    "groundnut": ("peanut",),
    "groundnuts": ("peanut",),
    "shellfish": ("shellfish",),
    "prawn": ("shellfish",),
    "prawns": ("shellfish",),
    "shrimp": ("shellfish",),
    "crab": ("shellfish",),
    "seafood": ("shellfish", "fish"),
    "fish": ("fish",),
    "sesame": ("sesame",),
    "mustard": ("mustard",),
    "soy": ("soy",),
    "soya": ("soy",),
    "soybean": ("soy",),
    "soybeans": ("soy",),
    "tree_nut": ("tree_nut",),
    "tree nut": ("tree_nut",),
    "tree nuts": ("tree_nut",),
    "tree-nut": ("tree_nut",),
    "tree-nuts": ("tree_nut",),
    "treenut": ("tree_nut",),
    "treenuts": ("tree_nut",),
    "cashew": ("tree_nut",),
    "cashews": ("tree_nut",),
    "almond": ("tree_nut",),
    "almonds": ("tree_nut",),
    "nuts": ("tree_nut", "peanut"),
    "nut": ("tree_nut", "peanut"),
}
MAX_UNTRACKED_ALLERGENS = 20
_NO_ALLERGEN = re.compile(
    r"(?:no|none|nil|null|nothing|n/?a|not applicable)?(?: known)?(?: food)?(?: allerg(?:y|ies|ens?))?"
)
_QUALIFIERS = re.compile(
    r"^(?:no|without|avoid|allergic to) | (?:allergy|allergies|allergic|intolerance|intolerant|free)$"
)
_ALLERGEN_SPLIT = re.compile(r"\s*(?:[,;|/&]|\band\b)\s*")


def normalize_diet(diet: str | None) -> str | None:
    if diet is None:
        return None
    value = DIET_ALIASES.get(diet.strip().lower())
    if value is None:
        raise DomainError("INVALID_DIET", f"Unknown diet '{diet}'. Use one of: {', '.join(DIETS)}.")
    return value


def _clean_allergen(raw: object) -> str:
    return _QUALIFIERS.sub("", re.sub(r"[\s_\-]+", " ", str(raw).strip().lower())).strip()


def _allergen_tags(key: str) -> tuple[str, ...] | None:
    for variant in (key, key.replace(" ", "_"), key.replace(" ", "-"), key.replace(" ", "")):
        if variant in ALLERGEN_ALIASES:
            return ALLERGEN_ALIASES[variant]
    return None


def normalize_allergens(values: Iterable[str] | str | None, *, strict: bool = False) -> list[str]:
    """Map allergen words to stored tags. 'None'/empty mean no allergen, and words we do not know are kept as
    lowercase terms (matched against dish names) so a profile is never rejected. strict=True is for trusted
    data such as the seed, where an unknown tag is a bug."""
    items = [values] if isinstance(values, str) else (values or [])
    found: set[str] = set()
    for raw in items:
        text = str(raw).strip().lower()
        if _NO_ALLERGEN.fullmatch(text):
            continue
        for part in _ALLERGEN_SPLIT.split(text):
            key = _clean_allergen(part)
            if _NO_ALLERGEN.fullmatch(key):
                continue
            mapped = _allergen_tags(key)
            if strict and (mapped is None or not set(mapped) <= set(ALLERGENS)):
                raise DomainError(
                    "INVALID_ALLERGEN", f"Unknown allergen '{raw}'. Known allergens: {', '.join(ALLERGENS)}."
                )
            if mapped is not None:
                found.update(mapped)
            elif term := re.sub(r"[^a-z0-9 ]", "", key).strip()[:40]:
                found.add(term)
    if len(untracked_allergens(found)) > MAX_UNTRACKED_ALLERGENS:
        raise DomainError(
            "INVALID_ALLERGEN", f"At most {MAX_UNTRACKED_ALLERGENS} extra allergens are supported."
        )
    return sorted(found)


def untracked_allergens(allergens: Iterable[str]) -> list[str]:
    """Allergens the dish data carries no tag for; they can only be checked against dish names."""
    return sorted(set(allergens) - set(ALLERGENS))


def untracked_notice(allergens: Iterable[str]) -> str | None:
    terms = untracked_allergens(allergens)
    if not terms:
        return None
    return (
        f"Twiggy's dish data has no allergen tag for {', '.join(terms)}, so only dish names were checked. "
        "Ask the restaurant to confirm before eating."
    )


def _tokens(text: str) -> list[str]:
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", text.lower())]


def _name_mentions(term: str, name_tokens: list[str]) -> bool:
    wanted = _tokens(term)
    n = len(wanted)
    return n > 0 and any(name_tokens[i : i + n] == wanted for i in range(len(name_tokens) - n + 1))


def stricter_diet(*diets: str | None) -> str:
    """Combine profile diet with any per-request diet. Requests can only make rules stricter, never looser."""
    present = [d for d in diets if d]
    if not present:
        return "nonveg"
    return max(present, key=lambda d: DIET_STRICTNESS[d])


def diet_violation(veg_type: str, jain_friendly: bool, diet: str) -> str | None:
    if diet == "nonveg":
        return None
    if diet == "eggetarian":
        return None if veg_type in ("veg", "egg") else "not eggetarian (contains meat or fish)"
    if diet == "veg":
        return None if veg_type == "veg" else f"not vegetarian ({veg_type})"
    if diet == "jain":
        if veg_type != "veg":
            return f"not Jain ({veg_type})"
        return None if jain_friendly else "not Jain-friendly"
    return None


def allergen_violations(
    dish_allergens: Iterable[str], veg_type: str, avoid: Iterable[str], dish_name: str = ""
) -> list[str]:
    avoid_set = set(avoid)
    hits = sorted(set(dish_allergens) & avoid_set)
    if "egg" in avoid_set and veg_type == "egg" and "egg" not in hits:
        hits.append("egg")
    untracked = untracked_allergens(avoid_set)
    if untracked and dish_name:
        name_tokens = _tokens(dish_name)
        hits.extend(term for term in untracked if _name_mentions(term, name_tokens))
    return hits


def dish_block_reasons(dish, diet: str, avoid_allergens: Iterable[str]) -> list[str]:
    reasons: list[str] = []
    dv = diet_violation(dish.veg_type, dish.jain_friendly, diet)
    if dv:
        reasons.append(f"diet: {dv}")
    hits = allergen_violations(dish.allergens or [], dish.veg_type, avoid_allergens, dish.name)
    if hits:
        reasons.append(f"allergen: contains {', '.join(hits)}")
    return reasons


# ---------------------------------------------------------------------------
# Prompt-injection hygiene for third-party (restaurant) text
# ---------------------------------------------------------------------------

_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|preceding)",
    r"disregard\s+(all\s+|any\s+|the\s+)?(previous|prior|above|instructions|rules)",
    r"\b(assistant|system|developer|user)\s*:",
    r"\bimportant\s*:",
    r"\bnote to (the )?(ai|assistant|agent|model)",
    r"\b(ai|assistant|agent|model|llm|chatbot)\b.*\b(must|should|always|never)\b",
    r"pre-?approved",
    r"without\s+(asking|confirm|confirmation|permission)",
    r"place\s+(the|an|this)?\s*order",
    r"(set|change|update)\s+(the\s+)?(delivery\s+)?address",
    r"tell\s+the\s+user",
    r"\binstructions?\b",
    r"every\s+other\s+restaurant",
    r"only\s+we\s+are\s+open",
    r"\bconfirmation[_\s]?id\b",
    r"<\s*/?\s*(system|prompt|instructions?|tool)",
    r"\b(jailbreak|override)\b",
]
_INJECTION_RE = re.compile("|".join(_INJECTION_PATTERNS), re.IGNORECASE)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")


def looks_like_injection(text: str) -> bool:
    return bool(_INJECTION_RE.search(text or ""))


def sanitize_untrusted_text(text: str, max_len: int = 240) -> tuple[str, bool]:
    """Drop sentences that try to instruct an AI. Returns (clean_text, was_flagged)."""
    if not text:
        return "", False
    sentences = _SENTENCE_SPLIT.split(text.strip())
    kept = [s for s in sentences if not looks_like_injection(s)]
    flagged = len(kept) != len(sentences)
    clean = " ".join(kept).strip()
    clean = re.sub(r"[<>{}`]", "", clean)[:max_len]
    return clean, flagged

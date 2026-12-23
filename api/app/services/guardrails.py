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
    "veg": "veg",
    "vegetarian": "veg",
    "eggetarian": "eggetarian",
    "egg": "eggetarian",
    "jain": "jain",
}
ALLERGENS = ("dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut")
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
    "soy": ("soy",),
    "soya": ("soy",),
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


def normalize_diet(diet: str | None) -> str | None:
    if diet is None:
        return None
    value = DIET_ALIASES.get(diet.strip().lower())
    if value is None:
        raise DomainError("INVALID_DIET", f"Unknown diet '{diet}'. Use one of: {', '.join(DIETS)}.")
    return value


def normalize_allergens(values: Iterable[str] | None) -> list[str]:
    out: set[str] = set()
    for raw in values or []:
        key = str(raw).strip().lower().replace("_", " ") if raw else ""
        if not key:
            continue
        mapped = ALLERGEN_ALIASES.get(key) or ALLERGEN_ALIASES.get(key.replace(" ", "_"))
        if mapped is None:
            raise DomainError(
                "INVALID_ALLERGEN", f"Unknown allergen '{raw}'. Known allergens: {', '.join(ALLERGENS)}."
            )
        out.update(mapped)
    return sorted(out)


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


def allergen_violations(dish_allergens: Iterable[str], veg_type: str, avoid: Iterable[str]) -> list[str]:
    avoid_set = set(avoid)
    hits = sorted(set(dish_allergens) & avoid_set)
    if "egg" in avoid_set and veg_type == "egg" and "egg" not in hits:
        hits.append("egg")
    return hits


def dish_block_reasons(dish, diet: str, avoid_allergens: Iterable[str]) -> list[str]:
    reasons: list[str] = []
    dv = diet_violation(dish.veg_type, dish.jain_friendly, diet)
    if dv:
        reasons.append(f"diet: {dv}")
    hits = allergen_violations(dish.allergens or [], dish.veg_type, avoid_allergens)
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

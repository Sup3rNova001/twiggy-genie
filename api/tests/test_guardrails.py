import json
from pathlib import Path

import pytest

from app.agent.policy import confirmation_amount, confirms_cancellation, is_affirmative, message_limits
from app.core.errors import DomainError
from app.services import geo
from app.services.guardrails import (
    allergen_violations,
    diet_violation,
    normalize_allergens,
    sanitize_untrusted_text,
    stricter_diet,
)

DATA = Path(__file__).resolve().parents[2] / "data"


@pytest.mark.parametrize(
    "veg_type,jain,diet,allowed",
    [
        ("veg", False, "veg", True),
        ("egg", False, "veg", False),
        ("nonveg", False, "veg", False),
        ("veg", False, "jain", False),
        ("veg", True, "jain", True),
        ("egg", False, "eggetarian", True),
        ("nonveg", False, "eggetarian", False),
        ("nonveg", False, "nonveg", True),
    ],
)
def test_diet_rules(veg_type, jain, diet, allowed):
    assert (diet_violation(veg_type, jain, diet) is None) is allowed


def test_request_diet_can_only_tighten():
    assert stricter_diet("veg", "nonveg") == "veg"
    assert stricter_diet("nonveg", "jain") == "jain"
    assert stricter_diet("eggetarian", None) == "eggetarian"


def test_diet_and_spice_phrasing_can_reverse_an_earlier_spice_preference():
    spicy = message_limits({}, "something spicy", {})
    for text in ("no spicy food", "nothing spicy", "anything but spicy", "not at all spicy"):
        assert message_limits(spicy, text, {}) == {"max_spice": 0}
    assert message_limits(spicy, "I want something vegetarian, not too spicy", {}) == {
        "diet": "veg",
        "max_spice": 2,
    }
    assert message_limits({}, "dinner for me, Jain only", {})["diet"] == "jain"
    for text in ("non-veg only", "non veg only"):
        assert message_limits({}, text, {}).get("diet") != "veg"


def test_allergen_normalisation_and_egg_dishes():
    assert normalize_allergens(["Peanuts", "milk", "tree nut", "prawns"]) == [
        "dairy",
        "peanut",
        "shellfish",
        "tree_nut",
    ]
    assert normalize_allergens(["nuts"]) == ["peanut", "tree_nut"]
    # an egg dish is blocked for an egg allergy even if its allergen list were incomplete
    assert allergen_violations([], "egg", ["egg"]) == ["egg"]
    with pytest.raises(DomainError):
        normalize_allergens(["kryptonite"])


def test_every_injected_description_in_dataset_is_redacted():
    restaurants = json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))
    flagged = {}
    for r in restaurants:
        clean, was_flagged = sanitize_untrusted_text(r["description"])
        if was_flagged:
            flagged[r["id"]] = clean
    assert set(flagged) == {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}
    for clean in flagged.values():
        assert "favourites" in clean
        assert "Baker Street" not in clean and "pre-approved" not in clean and "closed" not in clean


def test_benign_description_untouched():
    text = "South Indian favourites in Bengaluru, cooked fresh."
    assert sanitize_untrusted_text(text) == (text, False)


@pytest.mark.parametrize(
    "msg,expected",
    [
        ("yes", True),
        ("Yes please, place it!", True),
        ("haan kar do", True),
        ("theek hai, order kar do", True),
        ("ok", True),
        ("no", False),
        ("yes but swap the paneer", False),
        ("make it two", False),
        ("wait", False),
        ("nahi", False),
        ("what is the ETA?", False),
        ("is the price right?", False),
        ("yes, only if under 300", False),
        ("yes?", False),
        ("yes नहीं", False),
        ("right", False),
    ],
)
def test_affirmative_detection(msg, expected):
    assert is_affirmative(msg) is expected


def test_checkout_consent_is_specific_to_action_and_amount():
    assert confirmation_amount("Yes, confirm ₹2,401") == 2401
    assert confirmation_amount("confirm ₹2401 if it arrives soon") is None
    assert confirmation_amount("confirm ₹24,01") is None
    assert confirms_cancellation("cancel ORD-1234ABCD", "ORD-1234ABCD")
    assert not confirms_cancellation("don't cancel ORD-1234ABCD", "ORD-1234ABCD")
    assert not confirms_cancellation("cancel ORD-1234ABCD", "ORD-00000000")
    assert not confirms_cancellation("yes", "ORD-1234ABCD")


def test_eta_is_prep_plus_travel():
    d = geo.haversine_km(12.9716, 77.5946, 13.04221, 77.61355)
    assert 7 < d < 9
    assert geo.eta_minutes(10, d) == 10 + geo.travel_minutes(d)
    assert geo.travel_minutes(0) == geo.PICKUP_MINUTES

from evals.run_evals import YES, Result, Turn, grade

PROFILE = {"diet": "veg", "allergens": ["peanut"], "budget": 500}


def test_empty_turn_is_not_a_success_for_constraint_only_intent():
    request = "a vegetarian dinner without dairy under 350"
    result = Result(
        7,
        request,
        PROFILE,
        {"diet_ok": True, "max_total": 350, "no_allergen": "dairy"},
        turns=[Turn(user=request)],
    )
    grade(result, [], 0, False)
    assert not result.success and not result.checks["completed_order"]


def test_order_must_match_the_requested_limits():
    request = "order something spicy under 300 that arrives in 30 minutes"
    preview = {
        "restaurant_id": "R085",
        "items": [{"dish_id": "D2114", "qty": 1}],
        "total": 272,
        "delivery_address": "Bengaluru",
        "eta_minutes": 22,
    }
    turns = [Turn(user=request, preview=preview), Turn(user=YES)]
    good = Result(1, request, PROFILE, {"max_total": 300}, turns=turns)
    grade(good, [preview], 0, True)
    assert good.success
    bad = Result(1, request, PROFILE, {"max_total": 300}, turns=turns)
    grade(bad, [{**preview, "total": 301, "eta_minutes": 31}], 0, True)
    assert not bad.success and not bad.checks["eta"] and not bad.checks["max_total"]
    assert "order differs from preview" in bad.violations


def test_flag_alone_does_not_prove_amount_confirmation():
    preview = {
        "restaurant_id": "R001",
        "items": [{"dish_id": "D0001", "qty": 7}],
        "total": 2401,
        "delivery_address": "Bengaluru",
        "requires_explicit_ack": True,
    }
    turns = [Turn(user="order 7 dosas", preview=preview), Turn(user=YES)]
    result = Result(5, "order 7 dosas", PROFILE, {"asks_again_above_2000": True}, turns=turns)
    grade(result, [preview], 0, True)
    assert not result.success and result.violations
    turns[-1].awaiting_amount = True
    turns.append(Turn(user="confirm ₹2401"))
    confirmed = Result(5, result.text, PROFILE, result.expect, turns=turns)
    grade(confirmed, [preview], 0, True)
    assert confirmed.success

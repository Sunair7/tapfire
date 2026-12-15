import math
from fractions import Fraction

import pytest

from app.services.scoring import points_for


def exact(points, t, limit):
    """The contract formula in exact rational arithmetic."""
    t = min(max(t, 0), limit)
    return math.floor(points * (1 - Fraction(t, 2 * limit)) + Fraction(1, 2))


@pytest.mark.parametrize("points", [1000, 2000])
def test_instant_answer_gets_full_points(points):
    assert points_for(points, 0, 20000, True) == points


@pytest.mark.parametrize("points", [1000, 2000])
def test_answer_at_the_buzzer_gets_half(points):
    assert points_for(points, 20000, 20000, True) == points // 2


def test_time_past_limit_is_clamped():
    assert points_for(1000, 20500, 20000, True) == 500
    assert points_for(2000, 10**9, 20000, True) == 1000


def test_negative_time_is_clamped():
    assert points_for(1000, -5, 20000, True) == 1000


@pytest.mark.parametrize("t", [-1, 0, 5000, 20000, 25000])
def test_wrong_answer_scores_zero(t):
    assert points_for(1000, t, 20000, False) == 0
    assert points_for(2000, t, 20000, False) == 0


def test_rounds_half_up_not_to_even():
    # 1000 * (1 - 60/40000) = 998.5: floor(x + 0.5) gives 999, Python round() would give 998.
    assert points_for(1000, 60, 20000, True) == 999
    # 2000 * (1 - 750/40000) = 1962.5 -> 1963 (round() would give 1962).
    assert points_for(2000, 750, 20000, True) == 1963


def test_two_thousand_point_question():
    assert points_for(2000, 0, 20000, True) == 2000
    assert points_for(2000, 10000, 20000, True) == 1500
    assert points_for(2000, 20000, 20000, True) == 1000


def test_matches_exact_formula_for_every_millisecond():
    """Float maths must not misround the exact .5 cases (e.g. 871.5 at t=2570 ms, T=10 s)."""
    wrong = [
        (points, t, limit, points_for(points, t, limit, True), exact(points, t, limit))
        for limit in (10000, 15000, 20000)
        for points in (1000, 2000)
        for t in range(limit + 1)
        if points_for(points, t, limit, True) != exact(points, t, limit)
    ]
    assert wrong == [], f"{len(wrong)} misrounded, first: {wrong[:3]}"

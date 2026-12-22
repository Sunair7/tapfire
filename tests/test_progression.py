"""XP, levels, badges and streak rules (app/services/progression.py)."""

from datetime import date

import pytest

from app.services import progression as pg

Q = [{"points": 1000}, {"points": 2000}] + [{"points": 1000}] * 4


def ans(q, correct=True, points=None, time_ms=3000):
    full = Q[q]["points"]
    return {"q": q, "choice": 0, "correct": correct, "time_ms": time_ms,
            "points": (full if points is None else points) if correct else 0}  # fmt: skip


def player(*answers, rank=1, first_q=0, score=None):
    if score is None:
        score = sum(a["points"] for a in answers)
    return {"rank": rank, "first_q": first_q, "score": score, "answers": list(answers)}


def test_full_points_earn_20_and_half_points_earn_10():
    assert pg.xp_for(player(ans(0)), Q, 1, 1) == 20 + 10  # + taking part
    assert pg.xp_for(player(ans(0, points=500)), Q, 1, 1) == 10 + 10
    assert pg.xp_for(player(ans(0, points=750)), Q, 1, 1) == 15 + 10


def test_host_set_points_do_not_change_xp():
    # Q[1] is worth 2000: the same speed earns the same XP as a 1000-point question.
    assert pg.xp_for(player(ans(1, points=1500)), Q, 2, 1) == pg.xp_for(
        player(ans(0, points=750)), Q, 1, 1
    )


def test_wrong_answers_only_earn_taking_part():
    assert pg.xp_for(player(ans(0, correct=False)), Q, 1, 1) == 10
    assert pg.xp_for(player(), Q, 1, 1) == 0


def test_streak_bonus_from_the_third_in_a_row():
    five = player(*[ans(q) for q in range(5)])
    assert pg.xp_for(five, Q, 5, 1) == 5 * 20 + 3 * 5 + 10
    broken = player(ans(0), ans(1), ans(2, correct=False), ans(3), ans(4))
    assert pg.xp_for(broken, Q, 5, 1) == 4 * 20 + 10
    missing = player(ans(0), ans(1), ans(3), ans(4))  # no answer to q2 breaks the row
    assert pg.xp_for(missing, Q, 5, 1) == 4 * 20 + 10


@pytest.mark.parametrize(("rank", "bonus"), [(1, 30), (2, 20), (3, 10), (4, 0)])
def test_placement_needs_three_players(rank, bonus):
    p = player(ans(0), rank=rank)
    assert pg.xp_for(p, Q, 1, 3) == 30 + bonus
    assert pg.xp_for(p, Q, 1, 2) == 30


def test_no_placement_for_a_zero_score_tie():
    assert pg.xp_for(player(ans(0, correct=False), rank=1), Q, 1, 5) == 10


@pytest.mark.parametrize(
    ("xp", "level", "into", "needed", "title"),
    [
        (0, 1, 0, 100, "rookie"),
        (99, 1, 99, 100, "rookie"),
        (100, 2, 0, 200, "rookie"),
        (300, 3, 0, 300, "apprentice"),
        (1540, 6, 40, 600, "scholar"),
        (4500, 10, 0, 1000, "expert"),
        (19000, 20, 0, 2000, "legend"),
    ],
)
def test_level_info(xp, level, into, needed, title):
    assert pg.level_info(xp) == {
        "xp": xp, "level": level, "title": title, "into": into, "needed": needed,
    }  # fmt: skip


def test_titles_hold_until_the_next():
    assert [pg.title_for(n) for n in (2, 4, 7, 11, 15, 19, 99)] == [
        "rookie", "apprentice", "scholar", "expert", "mastermind", "genius", "legend",
    ]  # fmt: skip


def test_game_badges():
    five_fast = player(*[ans(q, time_ms=1500) for q in range(5)])
    solo = ["streak_5", "speed_demon", "perfect_game"]
    assert pg.game_badges(five_fast, Q, 5, 2) == ["first_win", *solo]
    assert pg.game_badges(five_fast, Q, 5, 1) == solo


def test_perfect_game_needs_five_played_from_the_start():
    four = player(*[ans(q) for q in range(4)], rank=2)
    assert "perfect_game" not in pg.game_badges(four, Q, 4, 2)
    late = player(*[ans(q) for q in range(1, 5)], first_q=1, rank=2)
    assert "perfect_game" not in pg.game_badges(late, Q, 5, 2)


def test_speed_demon_counts_only_correct_answers_under_two_seconds():
    p = player(ans(0, time_ms=1999), ans(1, time_ms=2000), ans(2, time_ms=500),
               ans(3, correct=False, time_ms=100), rank=2)  # fmt: skip
    assert "speed_demon" not in pg.game_badges(p, Q, 5, 3)
    p["answers"].append(ans(4, time_ms=1000))
    assert "speed_demon" in pg.game_badges(p, Q, 5, 3)


def test_no_first_win_for_a_zero_score():
    assert pg.game_badges(player(rank=1), Q, 3, 4) == []


def test_games_badges():
    assert pg.games_badges(9) == []
    assert pg.games_badges(10) == ["games_10"]


D = date(2026, 12, 16)


@pytest.mark.parametrize(
    ("streak", "last", "day", "expected"),
    [
        (0, None, D, (1, D)),
        (4, D, D, (4, D)),
        (4, date(2026, 12, 15), D, (5, D)),
        (4, date(2026, 12, 14), D, (1, D)),
        (4, date(2026, 12, 17), D, (4, date(2026, 12, 17))),  # an old game claimed late
    ],
)
def test_next_streak(streak, last, day, expected):
    assert pg.next_streak(streak, last, day) == expected


def test_current_streak_lapses_after_a_missed_day():
    assert pg.current_streak(3, D, D) == 3
    assert pg.current_streak(3, date(2026, 12, 15), D) == 3
    assert pg.current_streak(3, date(2026, 12, 14), D) == 0
    assert pg.current_streak(0, None, D) == 0


POLLS = [{"points": 1000}, {"type": "poll", "points": 0}, {"points": 1000},
         {"points": 1000}, {"points": 1000}, {"points": 1000}]  # fmt: skip


def vote(q, choice=1, time_ms=500):
    return {"q": q, "choice": choice, "correct": False, "time_ms": time_ms, "points": 0}


def test_polls_give_no_xp_and_do_not_break_a_streak():
    # q0 right, q1 poll, q2..q4 right: four quiz answers in a row, two of them past the 2nd.
    p = player(ans(0), vote(1), *[ans(q) for q in (2, 3, 4)])
    assert pg.xp_for(p, POLLS, 5, 1) == 4 * 20 + 2 * 5 + 10


def test_a_poll_vote_alone_is_not_taking_part():
    assert pg.xp_for(player(vote(1), rank=1, score=0), POLLS, 2, 1) == 0


def test_badges_count_quiz_questions_only():
    six = player(ans(0), vote(1), *[ans(q, time_ms=1000) for q in (2, 3, 4, 5)])
    assert pg.game_badges(six, POLLS, 6, 1) == ["streak_5", "speed_demon", "perfect_game"]
    # Five played questions but only four quiz questions: no perfect game, no 5-streak.
    five = player(ans(0), vote(1), *[ans(q) for q in (2, 3, 4)])
    assert pg.game_badges(five, POLLS, 5, 1) == []
    # Fast poll votes are not fast answers.
    votes = player(vote(1, time_ms=100), ans(0, time_ms=1000), ans(2, time_ms=1000), rank=2)
    assert "speed_demon" not in pg.game_badges(votes, POLLS, 3, 1)

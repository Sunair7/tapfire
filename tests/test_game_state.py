"""Pure game-state tests: every call gets an explicit `now`."""

import hashlib
import re
import threading
import time

import pytest

from app.services import game_state as gs
from app.services.game_state import GameError

QUIZ = {
    "title": "Test quiz",
    "questions": [
        {
            "text": "Q0",
            "options": ["a", "b", "c", "d"],
            "correct": [0],
            "time_limit": 20,
            "points": 1000,
        },
        {"text": "Q1", "options": ["yes", "no"], "correct": [1], "time_limit": 10, "points": 2000},
    ],
}
T0 = 100.0  # when question 0 opens in started()

QUESTION_KEYS = {"q", "total", "type", "text", "options", "time_limit_ms", "remaining_ms", "points"}
RESULTS_KEYS = {"q", "total", "is_last", "correct", "counts", "answered", "eligible", "standings"}
STANDING_KEYS = {
    "id",
    "nickname",
    "score",
    "rank",
    "last_points",
    "last_correct",
    "answered_last",
    "correct_count",
    "connected",
}
HOST_KEYS = {
    "votes",
    "saves_history",
    "report_url",
    "status",
    "code",
    "q",
    "total",
    "quiz_title",
    "lobby",
    "question",
    "answer_count",
    "results",
    "final",
}
PLAYER_KEYS = {
    "status", "q", "total", "score", "answered", "choice", "question", "results", "final",
    "progress",
}  # fmt: skip


def new_game(max_players=60):
    return gs.create_game(QUIZ, max_players, 0.0)


def err(fn, *args):
    with pytest.raises(GameError) as exc:
        fn(*args)
    return exc.value.code


def started(names=("Ana", "Bob")):
    """A game with connected players (sids s0, s1, ...) and question 0 open at T0."""
    g = new_game()
    players = [g.add_player(n, f"s{i}", 1.0) for i, n in enumerate(names)]
    g.start(T0)
    return g, players


# ---- add_player ----


@pytest.mark.parametrize(
    "raw", ["", "a", "  a  ", "x" * 17, "\U0001f600\U0001f600", "ab!", None, 42, ["Ana"]]
)
def test_add_player_rejects_invalid_nickname(raw):
    assert err(new_game().add_player, raw, "s", 1.0) == "nickname_invalid"


def test_add_player_normalizes_nickname():
    g = new_game()
    p = g.add_player("  Ａna \t  Maria ", "s", 5.0)
    assert p.nickname == "Ana Maria"
    assert p.sid == "s" and p.connected and p.first_q == 0 and p.score == 0
    assert g.players[p.pid] is p and g.touched == 5.0


def test_nickname_taken_ignores_case_width_and_spacing():
    g = new_game()
    g.add_player("Ana Maria", "s1", 1.0)
    for raw in ["ana maria", "ANA MARIA", " Ana   Maria ", "ＡＮＡ maria"]:
        assert err(g.add_player, raw, "s2", 1.0) == "nickname_taken"


@pytest.mark.parametrize("raw", ["fuck", "f_u_c_k", "fuck 99", "sh-it 2"])
def test_nickname_blocked(raw):
    assert err(new_game().add_player, raw, "s", 1.0) == "nickname_blocked"


def test_full_lobby_gives_away_the_seat_of_a_player_who_left():
    g = new_game(max_players=2)
    a = g.add_player("Ana", "s1", 1.0)
    b = g.add_player("Bob", "s2", 1.0)
    assert err(g.add_player, "Cyd", "s3", 1.0) == "game_full"
    g.disconnect(b.pid, "s2")
    assert err(g.add_player, "ana", "s3", 1.0) == "nickname_taken"
    assert b.pid in g.players  # a refused join takes nobody's seat
    c = g.add_player("Cyd", "s3", 1.0)
    assert set(g.players) == {a.pid, c.pid}
    assert err(g.rejoin, b.token, "s4", 1.0) == "token_invalid"


def test_running_game_keeps_offline_seats_and_a_kick_frees_one():
    g = new_game(max_players=2)
    a = g.add_player("Ana", "s1", 1.0)
    b = g.add_player("Bob", "s2", 1.0)
    g.start(2.0)
    g.disconnect(b.pid, "s2")
    assert err(g.add_player, "Cyd", "s3", 3.0) == "game_full"
    g.kick(a.pid)
    assert g.add_player("Cyd", "s3", 3.0).nickname == "Cyd"
    assert g.rejoin(b.token, "s4", 3.0)[0] is b


def test_a_huge_nickname_is_refused_before_it_is_normalized(monkeypatch):
    from app.services import moderation

    monkeypatch.setattr(moderation, "unicodedata", None)  # normalizing would raise
    assert moderation.normalize_nickname("a" + "\u0300\u0316" * 40) is None


def test_join_after_end_is_game_over():
    g = new_game()
    g.end(1.0)
    assert err(g.add_player, "Ana", "s", 2.0) == "game_over"


def test_player_ids_and_tokens_are_unique():
    g = new_game()
    players = [g.add_player(f"Zq{i:02d}", f"s{i}", 1.0) for i in range(40)]
    assert len({p.pid for p in players}) == 40
    assert len({p.token for p in players}) == 40
    assert all(re.fullmatch(r"[0-9a-f]{8}", p.pid) for p in players)


# ---- late join ----


def test_late_joiner_starts_at_next_question():
    g, (ana,) = started(("Ana",))
    bob = g.add_player("Bob", "s9", T0 + 1)
    assert bob.first_q == 1
    assert err(g.submit_answer, bob.pid, 0, 0, T0 + 2) == "not_open"
    assert g.player_state(bob.pid, T0 + 2)["question"] is None
    assert g.answer_count_payload() == {"answered": 0, "eligible": 1}
    _, done = g.submit_answer(ana.pid, 0, 0, T0 + 3)
    assert done is True  # the late joiner does not hold the question open

    g.close_question(None, T0 + 4)
    cyd = g.add_player("Cyd", "s8", T0 + 5)
    assert cyd.first_q == 1  # joined during results

    assert g.advance(T0 + 10)[0] == gs.QUESTION
    assert g.player_state(bob.pid, T0 + 10)["question"]["q"] == 1
    for p in (ana, bob, cyd):
        g.submit_answer(p.pid, 1, 1, T0 + 11)
    assert g.answer_count_payload() == {"answered": 3, "eligible": 3}


# ---- submit_answer ----


def test_unknown_player_is_not_joined():
    g, _ = started()
    assert err(g.submit_answer, "nobody", 0, 0, T0 + 1) == "not_joined"


def test_not_open_in_lobby_results_and_ended():
    g = new_game()
    a = g.add_player("Ana", "s", 1.0)
    assert err(g.submit_answer, a.pid, -1, 0, 1.0) == "not_open"
    assert err(g.submit_answer, a.pid, 0, 0, 1.0) == "not_open"
    g.start(T0)
    g.close_question(None, T0 + 1)
    assert err(g.submit_answer, a.pid, 0, 0, T0 + 2) == "not_open"
    g.end(T0 + 3)
    assert err(g.submit_answer, a.pid, 0, 0, T0 + 4) == "not_open"


@pytest.mark.parametrize("q", [1, -1, "0", 0.0, None, False, [0]])
def test_wrong_question(q):
    g, (a, _) = started()
    assert err(g.submit_answer, a.pid, q, 0, T0 + 1) == "wrong_question"


def test_bool_q_is_not_question_one():
    g, (a, _) = started()
    g.close_question(None, T0 + 1)
    g.advance(T0 + 2)
    assert err(g.submit_answer, a.pid, True, 1, T0 + 3) == "wrong_question"


@pytest.mark.parametrize("choice", [-1, 4, True, False, "0", 0.0, None, [0]])
def test_invalid_choice(choice):
    g, (a, _) = started()
    assert err(g.submit_answer, a.pid, 0, choice, T0 + 1) == "invalid_choice"
    assert 0 not in a.answers


def test_invalid_choice_uses_this_questions_option_count():
    g, (a, _) = started()
    g.close_question(None, T0 + 1)
    g.advance(T0 + 2)  # question 1 has 2 options
    assert err(g.submit_answer, a.pid, 1, 2, T0 + 3) == "invalid_choice"


def test_duplicate_answer_is_rejected_and_not_scored_twice():
    g, (a, _) = started()
    g.submit_answer(a.pid, 0, 0, T0)
    assert err(g.submit_answer, a.pid, 0, 0, T0 + 1) == "duplicate"
    assert err(g.submit_answer, a.pid, 0, 1, T0 + 1) == "duplicate"
    assert a.score == 1000 and a.answers[0].choice == 0


def test_grace_boundary():
    g, (a, b) = started()
    assert g.deadline == T0 + 20
    g.submit_answer(a.pid, 0, 0, T0 + 20.5)  # exactly deadline + grace: accepted
    assert err(g.submit_answer, b.pid, 0, 0, T0 + 20.501) == "late"
    answer = a.answers[0]
    assert answer.time_ms == 20000 and answer.points == 500  # clamped to the limit


def test_time_is_measured_from_question_start():
    g, (a, b) = started()
    g.submit_answer(a.pid, 0, 0, T0 + 2.5)
    g.submit_answer(b.pid, 0, 3, T0 + 1.0)
    assert (a.answers[0].time_ms, a.answers[0].correct, a.answers[0].points) == (2500, True, 938)
    assert (b.answers[0].time_ms, b.answers[0].correct, b.answers[0].points) == (1000, False, 0)
    assert (a.score, b.score) == (938, 0)


def test_everyone_answered():
    g, (a, b) = started()
    assert g.submit_answer(a.pid, 0, 0, T0 + 1) == (g.round, False)
    assert g.everyone_answered() == (g.round, False)
    assert g.submit_answer(b.pid, 0, 1, T0 + 2) == (g.round, True)
    assert g.everyone_answered() == (g.round, True)


def test_everyone_answered_ignores_disconnected_non_answerer():
    g, (a, b) = started()
    assert g.disconnect(b.pid, "s1") is True
    assert g.submit_answer(a.pid, 0, 0, T0 + 1)[1] is True


def test_disconnect_of_last_non_answerer_allows_close():
    g, (a, b) = started()
    g.submit_answer(a.pid, 0, 0, T0 + 1)
    assert g.everyone_answered()[1] is False
    g.disconnect(b.pid, "s1")
    assert g.everyone_answered()[1] is True


def test_nobody_connected_does_not_count_as_everyone_answered():
    g, (a, b) = started()
    g.disconnect(a.pid, "s0")
    g.disconnect(b.pid, "s1")
    assert g.everyone_answered()[1] is False


def test_everyone_answered_false_outside_question():
    g = new_game()
    g.add_player("Ana", "s", 1.0)
    assert g.everyone_answered()[1] is False


# ---- close_question ----


def test_close_question_is_idempotent_and_ignores_stale_rounds():
    g, _ = started()
    r = g.round
    assert g.close_question(r - 1, T0 + 1) is None
    assert g.status == gs.QUESTION
    res = g.close_question(r, T0 + 1)
    assert res is not None and g.status == gs.RESULTS and g.round == r + 1
    assert g.close_question(r, T0 + 2) is None
    assert g.close_question(None, T0 + 2) is None
    assert g.last_results is res


def test_close_with_round_none_closes_whatever_is_open():
    g, _ = started()
    assert g.close_question(None, T0 + 1)["q"] == 0
    assert g.status == gs.RESULTS


def test_old_timer_does_not_close_next_question():
    g, _ = started()
    r0 = g.round
    g.close_question(None, T0 + 1)
    g.advance(T0 + 2)
    assert g.close_question(r0, T0 + 3) is None
    assert g.status == gs.QUESTION and g.q == 1


def test_close_in_lobby_returns_none():
    g = new_game()
    assert g.close_question(None, 1.0) is None
    assert g.status == gs.LOBBY


def test_results_payload():
    g, (a, b, c, d) = started(("Ana", "Bob", "Cyd", "Dee"))
    g.submit_answer(a.pid, 0, 0, T0)  # correct, 1000
    g.submit_answer(b.pid, 0, 2, T0 + 1)  # wrong
    g.submit_answer(c.pid, 0, 0, T0 + 5)  # correct, 875
    g.disconnect(c.pid, "s2")  # answered then left: still counted
    g.disconnect(d.pid, "s3")  # left without answering: not eligible
    res = g.close_question(None, T0 + 6)
    assert set(res) == RESULTS_KEYS
    assert {k: v for k, v in res.items() if k != "standings"} == {
        "q": 0,
        "total": 2,
        "is_last": False,
        "correct": [0],
        "counts": [2, 0, 1, 0],
        "answered": 3,
        "eligible": 3,
    }
    assert all(set(row) == STANDING_KEYS for row in res["standings"])
    assert res["standings"][0] == {
        "id": a.pid,
        "nickname": "Ana",
        "score": 1000,
        "rank": 1,
        "last_points": 1000,
        "last_correct": True,
        "answered_last": True,
        "correct_count": 1,
        "connected": True,
    }
    assert [
        (r["nickname"], r["score"], r["rank"], r["answered_last"], r["connected"])
        for r in res["standings"]
    ] == [
        ("Ana", 1000, 1, True, True),
        ("Cyd", 875, 2, True, False),
        ("Bob", 0, 3, True, True),
        ("Dee", 0, 3, False, False),
    ]


def test_results_is_last_on_final_question():
    g, _ = started()
    g.close_question(None, T0 + 1)
    g.advance(T0 + 2)
    res = g.close_question(None, T0 + 3)
    assert res["is_last"] is True and res["q"] == 1 and res["correct"] == [1]
    assert res["counts"] == [0, 0]


# ---- flow ----


def test_start_needs_lobby_and_a_connected_player():
    g = new_game()
    assert err(g.start, T0) == "bad_state"
    a = g.add_player("Ana", "s", 1.0)
    g.disconnect(a.pid, "s")
    assert err(g.start, T0) == "bad_state"
    g.rejoin(a.token, "s2", 2.0)
    assert g.start(T0) == g.round
    assert (g.status, g.q, g.q_started, g.deadline) == (gs.QUESTION, 0, T0, T0 + 20)
    assert err(g.start, T0 + 1) == "bad_state"


def test_advance_and_end_state_machine():
    g = new_game()
    assert err(g.advance, 1.0) == "bad_state"  # lobby
    g.add_player("Ana", "s", 1.0)
    r0 = g.start(T0)
    assert err(g.advance, T0 + 1) == "bad_state"  # question open
    g.close_question(None, T0 + 1)
    status, r1 = g.advance(T0 + 2)
    assert status == gs.QUESTION and r1 == g.round and r1 > r0
    assert (g.q, g.deadline) == (1, T0 + 12)
    g.close_question(None, T0 + 3)
    assert g.advance(T0 + 4) == (gs.ENDED, None)
    assert g.status == gs.ENDED and g.ended_at == T0 + 4
    assert g.final == {"total": 2, "standings": g.standings(), "poll_only": False}
    for action in (g.advance, g.end, g.start):
        assert err(action, T0 + 5) == "bad_state"


def test_end_from_lobby():
    g = new_game()
    g.end(1.0)
    assert g.status == gs.ENDED and g.final == {"total": 2, "standings": [], "poll_only": False}


def test_end_mid_question_keeps_answers_and_stops_answers():
    g, (a, b) = started()
    r = g.round
    g.submit_answer(a.pid, 0, 0, T0 + 2)
    g.end(T0 + 3)
    assert g.round != r and g.close_question(r, T0 + 4) is None
    assert [(s["nickname"], s["score"]) for s in g.final["standings"]] == [("Ana", 950), ("Bob", 0)]
    assert err(g.submit_answer, b.pid, 0, 0, T0 + 4) == "not_open"


# ---- standings ----


def test_standings_order_and_competition_ranking():
    g = new_game()
    names = ["Dan", "Bea", "Ari", "Eve", "Cyd"]  # join order
    p = {n: g.add_player(n, f"s-{n}", 1.0) for n in names}
    g.start(T0)
    g.submit_answer(p["Cyd"].pid, 0, 0, T0)  # 1000 points, 0 ms
    g.submit_answer(p["Eve"].pid, 0, 0, T0 + 0.015625)  # still 1000 points, but 15 ms
    g.submit_answer(p["Bea"].pid, 0, 0, T0 + 5)  # 875, 5000 ms
    g.submit_answer(p["Ari"].pid, 0, 0, T0 + 5)  # 875, 5000 ms: tie with Bea
    g.submit_answer(p["Dan"].pid, 0, 1, T0 + 0.5)  # wrong
    rows = g.standings()
    assert [(r["nickname"], r["score"], r["rank"]) for r in rows] == [
        ("Cyd", 1000, 1),  # same score as Eve, fewer ms beats earlier join
        ("Eve", 1000, 2),
        ("Bea", 875, 3),  # equal score and ms share a rank, listed in join order
        ("Ari", 875, 3),
        ("Dan", 0, 5),
    ]


def test_correct_ms_sums_only_correct_answers():
    g, (a, b) = started()
    g.submit_answer(a.pid, 0, 0, T0 + 4)
    g.submit_answer(b.pid, 0, 1, T0 + 1)
    g.close_question(None, T0 + 5)
    g.advance(T0 + 10)
    g.submit_answer(a.pid, 1, 0, T0 + 11)
    g.submit_answer(b.pid, 1, 1, T0 + 12)
    assert (a.correct_ms, b.correct_ms) == (4000, 2000)
    rows = g.standings()
    assert [r["correct_count"] for r in rows] == [1, 1]


# ---- kick, rejoin, disconnect ----


def test_kick_invalidates_token():
    g = new_game()
    a = g.add_player("Ana", "s1", 1.0)
    b = g.add_player("Bob", "s2", 1.0)
    g.disconnect(b.pid, "s2")
    assert g.kick(a.pid) == "s1"
    assert a.pid not in g.players
    assert err(g.rejoin, a.token, "s3", 2.0) == "token_invalid"
    assert err(g.kick, a.pid) == "player_not_found"
    assert g.kick(b.pid) is None  # offline player: no socket to drop


@pytest.mark.parametrize("pid", ["nope", "", None, 123, ["x"], {"a": 1}])
def test_kick_unknown_player(pid):
    g = new_game()
    g.add_player("Ana", "s1", 1.0)
    assert err(g.kick, pid) == "player_not_found"


def test_rejoin_returns_previous_sid_and_disconnect_matches_sid():
    g = new_game()
    a = g.add_player("Ana", "s1", 1.0)
    player, old = g.rejoin(a.token, "s2", 5.0)
    assert player is a and old == "s1" and a.sid == "s2" and g.touched == 5.0
    assert g.disconnect(a.pid, "s1") is False  # the replaced socket closing late
    assert a.connected
    assert g.disconnect(a.pid, "s2") is True
    assert not a.connected
    assert g.rejoin(a.token, "s3", 6.0) == (a, None)
    assert g.disconnect("nobody", "s3") is False


def test_rejoin_with_another_games_token():
    g1, g2 = new_game(), new_game()
    a = g1.add_player("Ana", "s1", 1.0)
    assert err(g2.rejoin, a.token, "s2", 2.0) == "token_invalid"


@pytest.mark.parametrize(
    "token",
    ["", "x", "garbage-token", "ñ" * 32, "\U0001f600", "\ud800", None, 42, ["t"], {"t": 1}],
    ids=[
        "empty",
        "short",
        "garbage",
        "non-ascii",
        "emoji",
        "lone-surrogate",
        "none",
        "int",
        "list",
        "dict",
    ],
)
def test_rejoin_bad_token(token):
    g = new_game()
    g.add_player("Ana", "s1", 1.0)
    assert err(g.rejoin, token, "s2", 2.0) == "token_invalid"


# ---- payloads ----


def test_question_payload_has_no_answer():
    g, _ = started()
    qp = g.question_payload(T0 + 2.5)
    assert set(qp) == QUESTION_KEYS
    assert qp == {
        "q": 0,
        "total": 2,
        "type": "mc",
        "text": "Q0",
        "options": ["a", "b", "c", "d"],
        "time_limit_ms": 20000,
        "remaining_ms": 17500,
        "points": 1000,
    }
    qp["options"].append("hacked")
    assert QUIZ["questions"][0]["options"] == ["a", "b", "c", "d"]
    assert g.question_payload(T0 + 60)["remaining_ms"] == 0


def test_lobby_payload():
    g = new_game(max_players=7)
    a = g.add_player("Ana", "s1", 1.0)
    b = g.add_player("Bob", "s2", 1.0)
    g.disconnect(b.pid, "s2")
    assert g.lobby_payload() == {
        "players": [
            {"id": a.pid, "nickname": "Ana", "connected": True},
            {"id": b.pid, "nickname": "Bob", "connected": False},
        ],
        "count": 1,
        "max": 7,
    }


def test_host_state_in_every_status():
    g = new_game()
    g.add_player("Ana", "s", 1.0)
    hs = g.host_state(1.0)
    assert set(hs) == HOST_KEYS
    assert hs == {
        "status": "lobby",
        "code": g.code,
        "q": -1,
        "total": 2,
        "quiz_title": "Test quiz",
        "lobby": g.lobby_payload(),
        "question": None,
        "answer_count": None,
        "results": None,
        "final": None,
        "saves_history": False,
        "report_url": None,
        "votes": None,
    }

    g.start(T0)
    hs = g.host_state(T0 + 1)
    assert hs["status"] == "question"
    assert hs["question"] == g.question_payload(T0 + 1)
    assert hs["answer_count"] == {"answered": 0, "eligible": 1}
    assert hs["results"] is None and hs["final"] is None

    res = g.close_question(None, T0 + 2)
    hs = g.host_state(T0 + 2)
    assert hs["results"] == res
    assert hs["question"] == g.question_payload(T0 + 2)  # lets a reconnecting host redraw it
    assert hs["answer_count"] is None and hs["final"] is None

    g.end(T0 + 3)
    hs = g.host_state(T0 + 3)
    assert hs["final"] == g.final and hs["results"] is None and hs["question"] is None


def test_player_state_in_every_status():
    g = new_game()
    a = g.add_player("Ana", "s", 1.0)
    ps = g.player_state(a.pid, 1.0)
    assert set(ps) == PLAYER_KEYS
    assert ps == {
        "status": "lobby",
        "q": -1,
        "total": 2,
        "score": 0,
        "answered": False,
        "choice": None,
        "question": None,
        "results": None,
        "final": None,
        "progress": None,
    }

    g.start(T0)
    late = g.add_player("Late", "s9", T0 + 1)
    ps = g.player_state(a.pid, T0 + 1)
    assert ps["question"] == g.question_payload(T0 + 1) and ps["answered"] is False
    assert g.player_state(late.pid, T0 + 1)["question"] is None  # not eligible yet

    g.submit_answer(a.pid, 0, 0, T0 + 2)
    ps = g.player_state(a.pid, T0 + 3)
    assert (ps["answered"], ps["choice"], ps["question"]["q"]) == (True, 0, 0)
    assert ps["score"] == 0 and a.score == 950  # the new points would reveal the answer

    res = g.close_question(None, T0 + 4)
    ps = g.player_state(a.pid, T0 + 4)
    assert ps["status"] == "results" and ps["results"] == res and ps["answered"] is False
    assert (ps["choice"], ps["question"]["q"], ps["score"]) == (0, 0, 950)
    ps = g.player_state(late.pid, T0 + 4)
    assert (ps["choice"], ps["question"]) == (None, None)

    g.end(T0 + 5)
    ps = g.player_state(a.pid, T0 + 5)
    assert ps["final"] == g.final and ps["results"] is None


# ---- registry ----


def test_codes_are_unique_six_digit_strings():
    codes = [gs.create_game(QUIZ, 60, 0.0).code for _ in range(300)]
    assert all(re.fullmatch(r"\d{6}", c) for c in codes)
    assert len(set(codes)) == 300
    assert all(gs.get_game(c).code == c for c in codes)


def test_code_collision_is_retried(monkeypatch):
    draws = iter([42, 42, 7])
    monkeypatch.setattr(gs.secrets, "randbelow", lambda _n: next(draws))
    assert gs.create_game(QUIZ, 60, 0.0).code == "000042"
    assert gs.create_game(QUIZ, 60, 0.0).code == "000007"


def test_get_game_needs_a_string_code():
    g = new_game()
    assert gs.get_game(g.code) is g
    for bad in (int(g.code), None, [g.code]):
        assert gs.get_game(bad) is None


def test_ended_game_is_purged_after_ttl():
    ended = gs.create_game(QUIZ, 60, 0.0)
    ended.end(10.0)
    live = gs.create_game(QUIZ, 60, 0.0)
    gs.bind_sid("old-sid", ended.code, gs.HOST)
    gs.create_game(QUIZ, 60, 10.0 + gs.ENDED_TTL)  # exactly at the TTL: kept
    assert gs.get_game(ended.code) is ended
    gs.create_game(QUIZ, 60, 10.0 + gs.ENDED_TTL + 1)
    assert gs.get_game(ended.code) is None
    assert gs.lookup_sid("old-sid") is None
    assert gs.get_game(live.code) is live


def test_idle_game_is_purged():
    idle = gs.create_game(QUIZ, 60, 0.0)
    busy = gs.create_game(QUIZ, 60, 0.0)
    busy.add_player("Ana", "s", 100.0)
    gs.create_game(QUIZ, 60, gs.IDLE_TTL + 50.0)
    assert gs.get_game(idle.code) is None
    assert gs.get_game(busy.code) is busy


def test_is_host():
    g, other = new_game(), new_game()
    assert gs.is_host(g, [[other.code, other.host_token], [g.code, g.host_token]])
    for hosted in (
        [[g.code, "wrong"]],
        [[g.code, other.host_token]],
        [[other.code, g.host_token]],
        [[g.code, None]],
        [[g.code, 123]],
        [[g.code, "ñ"]],
        [[g.code]],
        [],
        None,
        {g.code: g.host_token},
        [g.host_token],
    ):
        assert not gs.is_host(g, hosted)


def test_sid_registry():
    gs.bind_sid("sid-1", "123456", "pid-1")
    assert gs.lookup_sid("sid-1") == ("123456", "pid-1")
    assert gs.unbind_sid("sid-1") == ("123456", "pid-1")
    assert gs.unbind_sid("sid-1") is None
    assert gs.lookup_sid("sid-1") is None


# ---- record (saved history, docs/CONTRACT.md section 9) ----


def hosted_game():
    return gs.create_game(QUIZ, 60, 0.0, host_user_id=7, quiz_id=3)


def test_record_is_none_unless_a_logged_in_host_finished_a_started_game():
    g, _ = started()
    assert g.record() is None  # still running
    g.end(T0 + 1)
    assert g.record() is None  # hosted while logged out
    lobby_only = hosted_game()
    lobby_only.add_player("Ana", "s0", 1.0)
    lobby_only.end(2.0)
    assert lobby_only.record() is None  # ended before the first question


def test_record_after_host_ends_early():
    g = hosted_game()
    ana = g.add_player("Ana", "s0", 1.0, user_id=42)
    bob = g.add_player("Bob", "s1", 1.0)
    g.start(T0)
    g.submit_answer(ana.pid, 0, 0, T0 + 5)  # correct, 5 s of 20
    g.submit_answer(bob.pid, 0, 2, T0 + 1)  # wrong
    g.close_question(None, T0 + 6)
    g.end(T0 + 7)  # host ends with question 1 never opened

    rec = g.record()
    assert rec["quiz_id"] == 3 and rec["host_user_id"] == 7
    assert rec["title"] == "Test quiz"
    assert rec["questions_played"] == 1
    assert [q["text"] for q in rec["questions"]] == ["Q0", "Q1"]
    assert rec["started_at"].tzinfo is not None
    assert rec["ended_at"] >= rec["started_at"]
    first, second = rec["players"]
    assert (first["nickname"], first["rank"], first["user_id"]) == ("Ana", 1, 42)
    assert first["answers"] == [
        {"q": 0, "choice": 0, "correct": True, "time_ms": 5000, "points": 875}
    ]
    assert first["correct_count"] == 1 and first["first_q"] == 0
    assert (second["nickname"], second["rank"], second["user_id"]) == ("Bob", 2, None)
    assert second["answers"][0]["correct"] is False and second["score"] == 0
    assert (first["pid"], second["pid"]) == (ana.pid, bob.pid)
    assert first["claim_hash"] is None  # linked players have nothing to claim
    assert second["claim_hash"] == hashlib.sha256(bob.token.encode()).hexdigest()
    assert rec["category"] is None  # the test quiz has none


def test_one_account_joins_a_game_once():
    g = hosted_game()
    g.add_player("Ana", "s0", 1.0, user_id=42)
    with pytest.raises(GameError) as err:
        g.add_player("Ana2", "s1", 1.0, user_id=42)
    assert err.value.code == "already_joined"
    g.add_player("Bob", "s2", 1.0)  # anonymous players are not limited
    g.add_player("Cyd", "s3", 1.0)


def test_progress_is_sent_to_online_players_and_kept_for_rejoins():
    g = hosted_game()
    ana = g.add_player("Ana", "s0", 1.0)
    bob = g.add_player("Bob", "s1", 1.0)
    g.disconnect(bob.pid, "s1")
    out = g.set_progress({ana.pid: {"xp_earned": 5}, bob.pid: {"xp_earned": 7}})
    assert out == [("s0", {"xp_earned": 5})]
    assert g.player_state(bob.pid, 2.0)["progress"] == {"xp_earned": 7}


def test_record_keeps_late_joiners_first_question_and_drops_kicked_players():
    g = hosted_game()
    ana = g.add_player("Ana", "s0", 1.0)
    eve = g.add_player("Eve", "s9", 1.0)
    g.start(T0)
    late = g.add_player("Cy", "s2", T0 + 1)
    g.kick(eve.pid)
    g.close_question(None, T0 + 2)
    g.advance(T0 + 3)
    g.submit_answer(late.pid, 1, 1, T0 + 4)
    g.close_question(None, T0 + 5)
    g.advance(T0 + 6)  # past the last question: the game ends
    assert g.status == gs.ENDED
    rec = g.record()
    names = {p["nickname"]: p for p in rec["players"]}
    assert set(names) == {"Ana", "Cy"}
    assert names["Cy"]["first_q"] == 1 and names["Ana"]["first_q"] == 0
    assert rec["questions_played"] == 2
    assert ana.answers == {}


# ---- polls (Phase 5) ----

POLL_QUIZ = {
    "title": "Mixed",
    "questions": [
        {"type": "poll", "text": "P0", "options": ["red", "blue", "green"], "correct": None,
         "time_limit": 20, "points": 0},
        {"text": "Q1", "options": ["yes", "no"], "correct": [1], "time_limit": 10, "points": 1000},
    ],
}  # fmt: skip


def poll_game(names=("Ana", "Bob", "Cyd")):
    g = gs.create_game(POLL_QUIZ, 60, 0.0)
    players = [g.add_player(n, f"s{i}", 1.0) for i, n in enumerate(names)]
    g.start(T0)
    return g, players


def test_a_poll_vote_scores_nothing_and_shows_live_counts():
    g, (ana, bob, _) = poll_game()
    payload = g.question_payload(T0)
    assert payload["type"] == "poll" and payload["points"] == 0 and "correct" not in payload
    assert g.poll_votes() == {"q": 0, "counts": [0, 0, 0]}
    g.submit_answer(ana.pid, 0, 1, T0 + 1)
    g.submit_answer(bob.pid, 0, 1, T0 + 2)
    assert g.poll_votes() == {"q": 0, "counts": [0, 2, 0]}
    assert g.host_state(T0 + 2)["votes"] == [0, 2, 0]
    assert (ana.score, ana.answers[0].correct, ana.answers[0].points) == (0, False, 0)
    assert err(g.submit_answer, ana.pid, 0, 2, T0 + 3) == "duplicate"
    results = g.close_question(g.round, T0 + 4)
    assert results["correct"] is None and results["counts"] == [0, 2, 0]
    assert g.poll_votes() is None and g.host_state(T0 + 4)["votes"] is None


def test_quiz_questions_never_show_live_counts():
    g, (ana, _) = started()
    g.submit_answer(ana.pid, 0, 0, T0 + 1)
    assert g.poll_votes() is None and g.host_state(T0 + 1)["votes"] is None
    assert g.question_payload(T0 + 1)["type"] == "mc"


def test_poll_only_final():
    g, _ = poll_game()
    g.end(T0 + 1)  # only the poll was played
    assert g.final["poll_only"] is True
    g, (ana, _, _) = poll_game()
    g.close_question(g.round, T0 + 1)
    g.advance(T0 + 2)
    g.submit_answer(ana.pid, 1, 1, T0 + 3)
    g.end(T0 + 4)
    assert g.final["poll_only"] is False
    assert g.final["standings"][0]["score"] > 0  # Ana answered the quiz question right


def test_a_kicked_voter_leaves_the_counts():
    g, (ana, bob, _) = poll_game()
    g.submit_answer(ana.pid, 0, 1, T0 + 1)
    g.submit_answer(bob.pid, 0, 2, T0 + 1)
    g.kick(ana.pid)
    assert g.poll_votes()["counts"] == [0, 0, 1]
    assert err(g.submit_answer, ana.pid, 0, 1, T0 + 2) == "not_joined"
    assert g.close_question(g.round, T0 + 3)["counts"] == [0, 0, 1]


def test_votes_racing_the_close_are_counted_or_refused():
    for _ in range(20):
        g, players = poll_game([f"Bot {i}" for i in range(12)])
        acks = []  # (choice, error code or None)
        gate = threading.Barrier(len(players) + 1)

        def vote(p, g=g, gate=gate, acks=acks):
            gate.wait()
            try:
                g.submit_answer(p.pid, 0, p.seq % 3, T0 + 1)
                acks.append((p.seq % 3, None))
            except GameError as e:
                acks.append((p.seq % 3, e.code))

        threads = [threading.Thread(target=vote, args=(p,)) for p in players]
        for t in threads:
            t.start()
        gate.wait()
        while not acks:  # close in the middle of the votes, not before them
            time.sleep(0)
        counts = g.close_question(g.round, T0 + 1)["counts"]
        for t in threads:
            t.join()
        assert len(acks) == 12 and {code for _, code in acks} <= {None, "not_open"}
        assert counts == [acks.count((k, None)) for k in range(3)]

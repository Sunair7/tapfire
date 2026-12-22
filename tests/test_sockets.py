"""Socket.IO event flow.

Time is faked through app.sockets.now, and question timers are recorded instead
of started, so no test waits on a real 10-20 s timer. Early closes still run in
real background threads: wait_for() polls for their events.
"""

import math
import subprocess
import sys
import threading
import time
from fractions import Fraction
from pathlib import Path

import pytest
from limits import parse

from app import socketio, sockets
from app.data.demo_quiz import DEMO_QUIZ
from app.services import game_state as gs
from app.services import rate_limit as rl

ROOT = Path(__file__).resolve().parents[1]
REAL_TIMER = sockets._timer

QUESTION_KEYS = {"q", "total", "type", "text", "options", "time_limit_ms", "remaining_ms", "points"}
HOST_STATE_KEYS = {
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
PLAYER_STATE_KEYS = {
    "status", "q", "total", "score", "answered", "choice", "question", "results", "final",
    "progress",
}  # fmt: skip
NAMES = ["Ana", "Bob", "Cyd"]


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(sockets, "now", c)
    return c


@pytest.fixture(autouse=True)
def timers(monkeypatch):
    """Record (code, round, delay) of each question timer instead of starting it."""
    calls = []
    real_start = socketio.start_background_task

    def start(target, *args, **kwargs):
        if target is REAL_TIMER:
            calls.append(args)
            return None
        return real_start(target, *args, **kwargs)

    monkeypatch.setattr(socketio, "start_background_task", start)
    return calls


def wait_for(client, name, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if any(p["name"] == name for p in list(client.queue)):
            return
        time.sleep(0.002)
    raise AssertionError(f"no {name!r} event")


def inbox(client):
    """Drain the client's received events into {name: [payload, ...]}."""
    out = {}
    for p in client.get_received():
        out.setdefault(p["name"], []).append(p["args"][0] if p["args"] else None)
    return out


@pytest.fixture
def connect(flask_app):
    return lambda: socketio.test_client(flask_app)


@pytest.fixture
def host(flask_app, http):
    location = http.post("/host").headers["Location"]
    sock = socketio.test_client(flask_app, flask_test_client=http)
    sock.code = location.rsplit("/", 1)[1]
    assert sock.emit("host_join", {"code": sock.code}, callback=True)["ok"] is True
    return sock


def join(client, code, nickname):
    ack = client.emit("join", {"code": code, "nickname": nickname}, callback=True)
    assert ack["ok"] is True, ack
    client.pid, client.token = ack["player_id"], ack["token"]
    return ack


@pytest.fixture
def players(host, connect):
    """Ana, Bob and Cyd joined in that order. All queues drained."""
    out = []
    for name in NAMES:
        join(c := connect(), host.code, name)
        out.append(c)
    for c in [host, *out]:
        c.get_received()
    return out


def exact_points(question, t_ms, correct):
    if not correct:
        return 0
    limit = question["time_limit"] * 1000
    t = min(max(t_ms, 0), limit)
    return math.floor(question["points"] * (1 - Fraction(t, 2 * limit)) + Fraction(1, 2))


# ---- host_join ----


def test_host_join_returns_host_state(flask_app, http):
    code = http.post("/host").headers["Location"].rsplit("/", 1)[1]
    sock = socketio.test_client(flask_app, flask_test_client=http)
    ack = sock.emit("host_join", {"code": code}, callback=True)
    assert ack["ok"] is True
    state = ack["state"]
    assert set(state) == HOST_STATE_KEYS
    assert state == {
        "status": "lobby",
        "code": code,
        "q": -1,
        "total": 5,
        "quiz_title": DEMO_QUIZ["title"],
        "lobby": {"players": [], "count": 0, "max": 60},
        "question": None,
        "answer_count": None,
        "results": None,
        "final": None,
        "saves_history": False,  # this test hosts while logged out
        "report_url": None,
        "votes": None,
    }
    # The host page sends host_join again on every reconnect.
    assert sock.emit("host_join", {"code": code}, callback=True)["ok"] is True


def test_host_join_rejects_other_clients(flask_app, host, connect):
    other_http = flask_app.test_client()
    other_http.post("/host")  # hosts a different game
    other = socketio.test_client(flask_app, flask_test_client=other_http)
    not_host = {"ok": False, "error": "not_host"}
    assert other.emit("host_join", {"code": host.code}, callback=True) == not_host
    assert connect().emit("host_join", {"code": host.code}, callback=True) == not_host


def test_host_join_unknown_game(host, connect):
    missing = f"{(int(host.code) + 1) % 10**6:06d}"
    ack = host.emit("host_join", {"code": missing}, callback=True)
    assert ack == {"ok": False, "error": "game_not_found"}
    for code in ("abcdef", "12345", int(host.code), None):
        ack = host.emit("host_join", {"code": code}, callback=True)
        assert ack == {"ok": False, "error": "invalid"}


# ---- who may send what ----


@pytest.mark.parametrize("event", ["start", "reveal", "next", "end", "kick"])
def test_host_events_from_other_sockets_are_not_host(event, host, players, connect):
    payload = {"player_id": players[1].pid} if event == "kick" else {}
    for sock in (players[0], connect()):
        assert sock.emit(event, payload, callback=True) == {"ok": False, "error": "not_host"}
    game = gs.get_game(host.code)
    assert game.status == gs.LOBBY and players[1].pid in game.players


def test_answer_from_host_or_unjoined_socket_is_not_joined(host, players, connect):
    assert host.emit("start", {}, callback=True) == {"ok": True}
    for sock in (host, connect()):
        ack = sock.emit("answer", {"q": 0, "choice": 0}, callback=True)
        assert ack == {"ok": False, "error": "not_joined"}


def test_socket_already_in_a_game_cannot_join_again(host, players):
    for sock in (players[0], host):
        ack = sock.emit("join", {"code": host.code, "nickname": "Zed"}, callback=True)
        assert ack == {"ok": False, "error": "invalid"}


# ---- a whole game ----

# (seconds after the question opened, choice) for Ana, Bob, Cyd. Exact binary fractions.
PLAN = [
    [(0.0, 0), (5.0, 0), (1.0, 1)],
    [(2.0, 0), (2.5, 1), (10.0, 1)],
    [(3.0, 1), (15.25, 1), (0.5, 2)],  # Bob answers inside the grace period
    [(0.75, 2), (1.0, 3), (7.5, 2)],
    [(0.75, 1), (10.0, 1), (0.25, 0)],  # 1962.5 rounds up to 1963
]
POINTS = [
    [1000, 875, 0],
    [0, 875, 500],
    [900, 500, 0],
    [975, 0, 750],
    [1963, 1500, 0],
]


def test_plan_points_follow_the_formula():
    for question, plan, points in zip(DEMO_QUIZ["questions"], PLAN, POINTS, strict=True):
        for (offset, choice), expected in zip(plan, points, strict=True):
            correct = choice in question["correct"]
            assert exact_points(question, round(offset * 1000), correct) == expected


def test_full_game_with_three_players(host, players, clock, timers):
    everyone = [host, *players]
    totals, correct_counts = [0, 0, 0], [0, 0, 0]
    questions = DEMO_QUIZ["questions"]

    for k, question in enumerate(questions):
        start = 2000.0 + 100 * k
        clock.t = start
        assert host.emit("start" if k == 0 else "next", {}, callback=True) == {"ok": True}
        game = gs.get_game(host.code)
        assert timers[-1] == (host.code, game.round, question["time_limit"] + 0.5)

        expected_q = {
            "q": k,
            "total": 5,
            "type": "mc",
            "text": question["text"],
            "options": question["options"],
            "time_limit_ms": question["time_limit"] * 1000,
            "remaining_ms": question["time_limit"] * 1000,
            "points": question["points"],
        }
        host_box = inbox(host)
        assert host_box["question"] == [expected_q]  # exact keys: no "correct"
        assert host_box["answer_count"] == [{"answered": 0, "eligible": 3}]
        for p in players:
            box = inbox(p)
            assert box["question"] == [expected_q]
            assert "answer_count" not in box  # host room only

        # Answer in time order; the last answer closes the question early.
        for i in sorted(range(3), key=lambda i: PLAN[k][i][0]):
            offset, choice = PLAN[k][i]
            clock.t = start + offset
            ack = players[i].emit("answer", {"q": k, "choice": choice}, callback=True)
            assert ack == {"ok": True}  # never says whether it was correct
        for c in everyone:
            wait_for(c, "results")

        for i in range(3):
            totals[i] += POINTS[k][i]
            correct_counts[i] += PLAN[k][i][1] in question["correct"]
        counts = [0] * len(question["options"])
        for _, choice in PLAN[k]:
            counts[choice] += 1
        order = sorted(range(3), key=lambda i: -totals[i])
        expected_standings = [
            {
                "id": players[i].pid,
                "nickname": NAMES[i],
                "score": totals[i],
                "rank": rank,
                "last_points": POINTS[k][i],
                "last_correct": PLAN[k][i][1] in question["correct"],
                "answered_last": True,
                "correct_count": correct_counts[i],
                "connected": True,
            }
            for rank, i in enumerate(order, 1)
        ]
        expected = {
            "q": k,
            "total": 5,
            "is_last": k == 4,
            "correct": question["correct"],
            "counts": counts,
            "answered": 3,
            "eligible": 3,
            "standings": expected_standings,
        }
        host_box = inbox(host)
        assert host_box["answer_count"] == [{"answered": n, "eligible": 3} for n in (1, 2, 3)]
        assert host_box["results"] == [expected]
        for p in players:
            assert inbox(p)["results"] == [expected]

    assert totals == [4838, 3750, 1250]
    clock.t = 3000.0
    assert host.emit("next", {}, callback=True) == {"ok": True}
    final = inbox(host)["game_over"][0]["standings"]
    assert [(s["nickname"], s["score"], s["rank"], s["correct_count"]) for s in final] == [
        ("Ana", 4838, 1, 4),
        ("Bob", 3750, 2, 4),
        ("Cyd", 1250, 3, 2),
    ]
    for p in players:
        assert inbox(p)["game_over"] == [{"total": 5, "standings": final, "poll_only": False}]
    assert host.emit("next", {}, callback=True) == {"ok": False, "error": "bad_state"}


# ---- host controls ----


def test_reveal_closes_question_early(host, players, clock):
    bad_state = {"ok": False, "error": "bad_state"}
    assert host.emit("reveal", {}, callback=True) == bad_state  # lobby
    assert host.emit("start", {}, callback=True) == {"ok": True}
    assert host.emit("start", {}, callback=True) == bad_state
    assert host.emit("next", {}, callback=True) == bad_state  # question still open
    clock.t += 1
    assert players[0].emit("answer", {"q": 0, "choice": 0}, callback=True) == {"ok": True}
    inbox(host)
    assert host.emit("reveal", {}, callback=True) == {"ok": True}
    (res,) = inbox(host)["results"]
    assert (res["answered"], res["eligible"], res["counts"]) == (1, 3, [1, 0, 0, 0])
    assert inbox(players[1])["results"] == [res]
    ack = players[1].emit("answer", {"q": 0, "choice": 0}, callback=True)
    assert ack == {"ok": False, "error": "not_open"}
    assert host.emit("reveal", {}, callback=True) == bad_state


def test_timer_closes_question_after_grace(host, players, clock, timers, monkeypatch):
    host.emit("start", {}, callback=True)
    code, round_, delay = timers[-1]
    assert (code, delay) == (host.code, 20.5)
    slept = []
    monkeypatch.setattr(gs.get_game(code).closed, "wait", slept.append)
    clock.t += 20.5  # last accepted moment
    assert players[0].emit("answer", {"q": 0, "choice": 0}, callback=True) == {"ok": True}
    inbox(host)
    REAL_TIMER(code, round_, delay)
    assert slept == [20.5]
    (res,) = inbox(host)["results"]
    assert (res["answered"], res["eligible"]) == (1, 3)
    assert res["standings"][0]["last_points"] == 500

    # A timer left over from an earlier question does nothing.
    host.emit("next", {}, callback=True)
    inbox(host)
    REAL_TIMER(code, round_, 0)
    assert gs.get_game(code).status == gs.QUESTION
    assert "results" not in inbox(host)


def test_end_mid_question(host, players, clock, connect):
    host.emit("start", {}, callback=True)
    clock.t += 2
    players[0].emit("answer", {"q": 0, "choice": 0}, callback=True)
    for c in [host, *players]:
        inbox(c)
    assert host.emit("end", {}, callback=True) == {"ok": True}
    (over,) = inbox(host)["game_over"]
    assert over["total"] == 5
    assert [(s["nickname"], s["score"], s["rank"]) for s in over["standings"]] == [
        ("Ana", 950, 1),
        ("Bob", 0, 2),
        ("Cyd", 0, 2),
    ]
    for p in players:
        assert inbox(p)["game_over"] == [over]
    assert host.emit("end", {}, callback=True) == {"ok": False, "error": "bad_state"}
    ack = players[1].emit("answer", {"q": 0, "choice": 0}, callback=True)
    assert ack == {"ok": False, "error": "not_open"}
    ack = connect().emit("join", {"code": host.code, "nickname": "Dee"}, callback=True)
    assert ack == {"ok": False, "error": "game_over"}
    state = host.emit("host_join", {"code": host.code}, callback=True)["state"]
    assert state["status"] == "ended" and state["final"] == over


def test_kick(host, players, connect):
    bob = players[1]
    assert host.emit("kick", {"player_id": bob.pid}, callback=True) == {"ok": True}
    assert [(p["name"], p["args"]) for p in bob.queue] == [("kicked", [{}])]
    assert not bob.is_connected()
    (lobby,) = inbox(host)["lobby_update"]
    assert [p["nickname"] for p in lobby["players"]] == ["Ana", "Cyd"] and lobby["count"] == 2
    ack = connect().emit("rejoin", {"code": host.code, "token": bob.token}, callback=True)
    assert ack == {"ok": False, "error": "token_invalid"}
    ack = host.emit("kick", {"player_id": bob.pid}, callback=True)
    assert ack == {"ok": False, "error": "player_not_found"}
    for pid in (5, None):
        ack = host.emit("kick", {"player_id": pid}, callback=True)
        assert ack == {"ok": False, "error": "invalid"}


def test_kick_of_last_non_answerer_closes_question(host, players):
    host.emit("start", {}, callback=True)
    for p in players[:2]:
        p.emit("answer", {"q": 0, "choice": 0}, callback=True)
    host.emit("kick", {"player_id": players[2].pid}, callback=True)
    wait_for(host, "results")
    (res,) = inbox(host)["results"]
    assert (res["answered"], res["eligible"]) == (2, 2)


# ---- players ----


def test_lobby_update_on_join_and_disconnect(host, connect):
    p = connect()
    ack = join(p, host.code, "Ana")
    assert ack["nickname"] == "Ana"
    assert ack["state"] == {
        "status": "lobby",
        "q": -1,
        "total": 5,
        "score": 0,
        "answered": False,
        "choice": None,
        "question": None,
        "results": None,
        "final": None,
        "progress": None,
    }
    entry = {"id": ack["player_id"], "nickname": "Ana", "connected": True}
    expected = {"players": [entry], "count": 1, "max": 60}
    assert inbox(host)["lobby_update"] == [expected]
    assert inbox(p)["lobby_update"] == [expected]
    p.disconnect()
    assert inbox(host)["lobby_update"] == [
        {"players": [{**entry, "connected": False}], "count": 0, "max": 60}
    ]


def test_join_errors(host, players, connect):
    def attempt(nickname):
        return connect().emit("join", {"code": host.code, "nickname": nickname}, callback=True)

    assert attempt("a") == {"ok": False, "error": "nickname_invalid"}
    assert attempt("ANA") == {"ok": False, "error": "nickname_taken"}
    assert attempt("f_u_c_k") == {"ok": False, "error": "nickname_blocked"}
    ack = connect().emit(
        "join", {"code": f"{(int(host.code) + 1) % 10**6:06d}", "nickname": "Dee"}, callback=True
    )
    assert ack == {"ok": False, "error": "game_not_found"}
    ack = connect().emit("join", {"code": "abcdef", "nickname": "Dee"}, callback=True)
    assert ack == {"ok": False, "error": "invalid"}


def test_rejoin_after_disconnect(host, players, clock, connect):
    ana = players[0]
    host.emit("start", {}, callback=True)
    inbox(host)
    ana.disconnect()
    (lobby,) = inbox(host)["lobby_update"]
    assert lobby["count"] == 2
    assert lobby["players"][0] == {"id": ana.pid, "nickname": "Ana", "connected": False}

    clock.t += 3
    tab = connect()
    ack = tab.emit("rejoin", {"code": host.code, "token": ana.token}, callback=True)
    assert (ack["ok"], ack["player_id"], ack["token"], ack["nickname"]) == (
        True,
        ana.pid,
        ana.token,
        "Ana",
    )
    state = ack["state"]
    assert set(state) == PLAYER_STATE_KEYS
    assert (state["status"], state["q"], state["answered"]) == ("question", 0, False)
    assert set(state["question"]) == QUESTION_KEYS and state["question"]["remaining_ms"] == 17000
    assert inbox(host)["lobby_update"][-1]["count"] == 3
    assert tab.emit("answer", {"q": 0, "choice": 0}, callback=True) == {"ok": True}

    # A second tab takes the player over; the first tab's socket no longer speaks for it.
    other_tab = connect()
    ack = other_tab.emit("rejoin", {"code": host.code, "token": ana.token}, callback=True)
    state = ack["state"]
    assert (state["answered"], state["choice"], state["score"]) == (True, 0, 0)
    assert "correct" not in state["question"]
    assert not tab.is_connected()  # the server closes the replaced socket
    assert gs.get_game(host.code).players[ana.pid].connected


def test_disconnect_of_last_non_answerer_closes_question(host, players):
    host.emit("start", {}, callback=True)
    for p in players[:2]:
        assert p.emit("answer", {"q": 0, "choice": 0}, callback=True) == {"ok": True}
    inbox(host)
    players[2].disconnect()
    wait_for(host, "results")
    (res,) = inbox(host)["results"]
    assert (res["answered"], res["eligible"]) == (2, 2)


def test_late_joiner_answers_from_next_question(host, players, clock, connect):
    host.emit("start", {}, callback=True)
    late = connect()
    ack = join(late, host.code, "Dee")
    assert ack["state"]["status"] == "question" and ack["state"]["question"] is None
    assert late.emit("answer", {"q": 0, "choice": 0}, callback=True) == {
        "ok": False,
        "error": "not_open",
    }
    host.emit("reveal", {}, callback=True)
    clock.t += 30
    host.emit("next", {}, callback=True)
    assert late.emit("answer", {"q": 1, "choice": 1}, callback=True) == {"ok": True}


# ---- rate limits ----


@pytest.fixture
def limits_on(flask_app, monkeypatch):
    monkeypatch.setitem(flask_app.config, "RATELIMIT_ENABLED", True)


def test_join_rate_limit_per_socket(host, connect, limits_on, monkeypatch):
    monkeypatch.setattr(rl, "EVENT_PER_SOCKET", parse("1000/second"))  # isolate the join limit
    p = connect()
    for _ in range(5):
        ack = p.emit("join", {"code": host.code, "nickname": "!"}, callback=True)
        assert ack == {"ok": False, "error": "nickname_invalid"}
    ack = p.emit("join", {"code": host.code, "nickname": "Ana"}, callback=True)
    assert ack == {"ok": False, "error": "rate_limited"}
    assert connect().emit("join", {"code": host.code, "nickname": "Ana"}, callback=True)["ok"]


def test_any_event_rate_limit_per_socket(host, connect, limits_on):
    p = connect()
    acks = [p.emit("answer", {"q": 0, "choice": 0}, callback=True) for _ in range(6)]
    assert acks[:5] == [{"ok": False, "error": "not_joined"}] * 5
    assert acks[5] == {"ok": False, "error": "rate_limited"}


def test_failed_code_lookups_limited_per_ip(host, connect, limits_on, monkeypatch):
    monkeypatch.setattr(rl, "EVENT_PER_SOCKET", parse("1000/second"))
    for _ in range(12):
        s = connect()
        for _ in range(5):
            ack = s.emit(
                "join",
                {"code": f"{(int(host.code) + 1) % 10**6:06d}", "nickname": "Ana"},
                callback=True,
            )
            assert ack == {"ok": False, "error": "game_not_found"}
    ack = connect().emit("join", {"code": host.code, "nickname": "Ana"}, callback=True)
    assert ack == {"ok": False, "error": "rate_limited"}


@pytest.mark.parametrize("event", ["rejoin", "host_join"])
def test_code_guessing_through_other_events_is_limited_per_ip(
    event, host, connect, limits_on, monkeypatch
):
    """game_not_found vs token_invalid/not_host tells a guesser which codes are live,
    so these lookups must count against the same per-IP budget as join."""
    monkeypatch.setattr(rl, "EVENT_PER_SOCKET", parse("1000/second"))
    for _ in range(12):
        s = connect()
        for _ in range(5):
            ack = s.emit(
                event, {"code": f"{(int(host.code) + 1) % 10**6:06d}", "token": "x"}, callback=True
            )
            assert ack == {"ok": False, "error": "game_not_found"}
    ack = connect().emit(event, {"code": host.code, "token": "x"}, callback=True)
    assert ack == {"ok": False, "error": "rate_limited"}


def test_a_classmates_typos_never_lock_out_the_host_or_a_player(
    flask_app, http, host, players, connect, limits_on, monkeypatch
):
    monkeypatch.setattr(rl, "allowed", lambda *a: False)  # this IP is over the limit
    code, ana = host.code, players[0]
    assert connect().emit("rejoin", {"code": code, "token": ana.token}, callback=True)["ok"]
    back = socketio.test_client(flask_app, flask_test_client=http)
    assert back.emit("host_join", {"code": code}, callback=True)["ok"]
    ack = connect().emit("rejoin", {"code": code, "token": "guess"}, callback=True)
    assert ack == {"ok": False, "error": "rate_limited"}


def test_a_phone_that_drops_while_joining_leaves_no_ghost(host, connect, monkeypatch):
    p = connect()
    real_bind = gs.bind_sid

    def drop_first(sid, *args):
        p.disconnect()  # its disconnect event finds nothing to release yet
        real_bind(sid, *args)

    monkeypatch.setattr(gs, "bind_sid", drop_first)
    p.emit("join", {"code": host.code, "nickname": "Ana"})
    game = gs.get_game(host.code)
    assert [x.connected for x in game.players.values()] == [False]
    assert game.players and not any(who != gs.HOST for _code, who in gs._sids.values())


def test_a_closed_question_wakes_its_timer(host, players, clock, timers):
    host.emit("start", {}, callback=True)
    thread = threading.Thread(target=REAL_TIMER, args=timers[-1], daemon=True)
    thread.start()
    host.emit("reveal", {}, callback=True)
    thread.join(3)  # it would sleep 20.5 s
    assert not thread.is_alive()


def test_socket_messages_are_capped_while_they_arrive():
    eio = socketio.server.eio
    assert eio.max_http_buffer_size == 16 * 1024
    assert eio._async["websocket"].keywords == {"max_message_size": 16 * 1024}


# ---- hostile input ----

BAD_PAYLOADS = [
    "junk",
    None,
    [1, 2],
    7,
    {"code": ["x"], "nickname": {"a": 1}, "token": [1], "q": "0", "choice": None, "player_id": [1]},
]


@pytest.mark.parametrize("payload", BAD_PAYLOADS, ids=["str", "none", "list", "int", "bad-fields"])
def test_malformed_payloads_get_error_acks(payload, host, players, connect):
    host.emit("start", {}, callback=True)
    cases = [
        (connect(), "host_join"),
        (connect(), "join"),
        (connect(), "rejoin"),
        (players[0], "answer"),
        (host, "kick"),
        (host, "host_join"),
    ]
    for sock, event in cases:
        ack = sock.emit(event, payload, callback=True)
        assert isinstance(ack, dict) and ack["ok"] is False and isinstance(ack["error"], str), (
            event,
            ack,
        )


def test_events_without_payload_get_error_acks(host, connect):
    for event in ("host_join", "join", "rejoin", "answer"):
        ack = connect().emit(event, callback=True)
        assert ack["ok"] is False, (event, ack)


def test_rejoin_with_unencodable_token_gets_error_ack(host, connect):
    ack = connect().emit("rejoin", {"code": host.code, "token": "\ud800"}, callback=True)
    assert ack == {"ok": False, "error": "token_invalid"}


# ---- app factory ----


def test_second_create_app_still_has_socket_handlers():
    """Run in a fresh interpreter: socket handlers must survive a second create_app()."""
    script = (
        "from app import create_app, socketio\n"
        "create_app('testing')\n"
        "app = create_app('testing')\n"
        "ack = socketio.test_client(app).emit('host_join', {'code': 'x'}, callback=True)\n"  # noqa: E501
        "print('ACK', ack)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=60
    )
    expected = "ACK {'ok': False, 'error': 'invalid'}"  # any ack proves the handler exists
    assert expected in out.stdout, out.stdout + out.stderr[-800:]


# ---- polls (Phase 5) ----


def test_poll_votes_reach_only_the_host_until_the_results(host, players, monkeypatch):
    game = gs.get_game(host.code)
    poll = {**DEMO_QUIZ["questions"][0], "type": "poll", "correct": None, "points": 0}
    monkeypatch.setattr(game, "questions", [poll, DEMO_QUIZ["questions"][1]])
    ana, bob, cyd = players
    assert host.emit("start", {"code": host.code}, callback=True)["ok"] is True
    assert inbox(host)["question"][0]["type"] == "poll"
    for c in players:
        assert "correct" not in inbox(c)["question"][0]

    assert ana.emit("answer", {"q": 0, "choice": 1}, callback=True) == {"ok": True}
    n = len(poll["options"])
    votes = [1 if i == 1 else 0 for i in range(n)]
    assert inbox(host)["poll_votes"] == [{"q": 0, "counts": votes}]
    assert all("poll_votes" not in inbox(c) for c in players)
    state = host.emit("host_join", {"code": host.code}, callback=True)
    assert state["state"]["votes"] == votes

    # A kicked player's vote leaves the bars at once.
    assert bob.emit("answer", {"q": 0, "choice": 0}, callback=True) == {"ok": True}
    inbox(host)
    assert host.emit("kick", {"player_id": bob.pid}, callback=True) == {"ok": True}
    assert inbox(host)["poll_votes"][-1] == {"q": 0, "counts": votes}

    assert host.emit("reveal", {"code": host.code}, callback=True)["ok"] is True
    results = inbox(cyd)["results"][0]
    assert results["correct"] is None and results["counts"] == votes
    assert {s["score"] for s in results["standings"]} == {0}

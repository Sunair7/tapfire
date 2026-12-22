"""Saving finished games from the live socket flow (docs/CONTRACT.md sections 3 and 9).

Time is faked and question timers are recorded, as in test_sockets.py.
"""

import logging
import re

import pytest
from conftest import log_in
from sqlalchemy import select
from test_quizzes import count, create, quiz_body
from test_sockets import PLAYER_STATE_KEYS, REAL_TIMER, Clock, inbox, join, wait_for

from app import db, socketio, sockets
from app.models import GameAnswer, GameSession, Participant
from app.services import history

OK = {"ok": True}


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr(sockets, "now", c)
    return c


@pytest.fixture(autouse=True)
def timers(monkeypatch):
    real_start = socketio.start_background_task

    def start(target, *args, **kwargs):
        return None if target is REAL_TIMER else real_start(target, *args, **kwargs)

    monkeypatch.setattr(socketio, "start_background_task", start)


@pytest.fixture
def host_id(make_user):
    return make_user("hana")


@pytest.fixture
def host_http(flask_app, host_id):
    return log_in(flask_app.test_client(), host_id)


@pytest.fixture
def quiz(host_http):
    """A saved 3-question quiz of the host: option 0 is right, 20 s, 1000 points."""
    return create(host_http, quiz_body(3))


def host_socket(flask_app, http, path):
    code = re.fullmatch(r"/host/(\d{6})", http.post(path).headers["Location"]).group(1)
    sock = socketio.test_client(flask_app, flask_test_client=http)
    sock.code = code
    ack = sock.emit("host_join", {"code": code}, callback=True)
    assert ack["ok"] is True
    sock.state = ack["state"]
    return sock


@pytest.fixture
def host(flask_app, host_http, quiz):
    return host_socket(flask_app, host_http, f"/quizzes/{quiz['id']}/host")


@pytest.fixture
def connect(flask_app):
    """connect() -> anonymous player socket; connect(http) -> one with that client's login."""
    return lambda http=None: socketio.test_client(flask_app, flask_test_client=http)


def answer(sock, q, choice):
    assert sock.emit("answer", {"q": q, "choice": choice}, callback=True) == OK


def received(sock):
    """[(event name, payload)] in arrival order; drains the queue."""
    return [(p["name"], p["args"][0] if p["args"] else None) for p in sock.get_received()]


def saved_games(flask_app):
    """[(GameSession fields, [(participant fields, [answer fields])])] from a fresh session."""
    with flask_app.app_context():
        out = []
        for g in db.session.scalars(select(GameSession).order_by(GameSession.id)):
            people = [
                (
                    (p.nickname, p.user_id, p.score, p.rank, p.correct_count, p.first_question),
                    [
                        (a.question_index, a.question_id, a.choice, a.correct, a.time_taken_ms,
                         a.points_awarded)
                        for a in p.answers
                    ],
                )
                for p in g.participants
            ]  # fmt: skip
            out.append((g, people))
        return out


def test_logged_in_host_game_is_saved(
    flask_app, host, host_http, host_id, quiz, connect, clock, make_user
):
    ana_id = make_user("ana")
    ana_http = log_in(flask_app.test_client(), ana_id)
    assert host.state["saves_history"] is True and host.state["report_url"] is None
    ana, bob, eve = connect(ana_http), connect(), connect()
    for sock, name in ((ana, "Ana"), (bob, "Bob"), (eve, "Eve")):
        join(sock, host.code, name)

    clock.t = 2000.0
    assert host.emit("start", {}, callback=True) == OK
    cyd = connect()
    join(cyd, host.code, "Cyd")  # late: can answer from question 1
    clock.t = 2001.0
    answer(eve, 0, 0)
    assert host.emit("kick", {"player_id": eve.pid}, callback=True) == OK  # not saved
    clock.t = 2002.0
    answer(ana, 0, 0)  # 2 s, right: 950
    clock.t = 2004.0
    answer(bob, 0, 1)  # wrong; everyone left has answered
    wait_for(host, "results")

    clock.t = 2100.0
    assert host.emit("next", {}, callback=True) == OK
    clock.t = 2101.0
    answer(ana, 1, 0)  # 975
    clock.t = 2103.0
    answer(cyd, 1, 0)  # 925; Bob never answers
    assert host.emit("reveal", {}, callback=True) == OK

    clock.t = 2200.0
    assert host.emit("next", {}, callback=True) == OK
    clock.t = 2202.0
    answer(bob, 2, 0)  # 950
    clock.t = 2205.0
    answer(ana, 2, 1)  # wrong; Cyd never answers
    assert host.emit("reveal", {}, callback=True) == OK
    for sock in (host, ana, bob, cyd):
        sock.get_received()

    clock.t = 2300.0
    assert host.emit("next", {}, callback=True) == OK  # past the last question

    (game, people), = saved_games(flask_app)  # fmt: skip
    url = f"/history/{game.id}"
    events = received(host)
    assert [name for name, _ in events] == ["game_over", "game_saved"]
    assert events[1][1] == {"report_url": url}
    for sock in (ana, bob, cyd):
        box = inbox(sock)
        assert "game_over" in box and "game_saved" not in box

    qids = [q["id"] for q in quiz["quiz"]["questions"]]
    assert (game.quiz_id, game.host_id, game.join_code, game.status, game.title) == (
        quiz["id"],
        host_id,
        host.code,
        "ended",
        "Space Trivia",
    )
    assert game.quiz_snapshot == quiz["quiz"]["questions"]  # ids included
    assert (game.question_count, game.questions_played, game.player_count) == (3, 3, 3)
    assert game.started_at.tzinfo is not None and game.ended_at >= game.started_at
    assert people == [
        (("Ana", ana_id, 1925, 1, 2, 0), [(0, qids[0], 0, True, 2000, 950),
                                          (1, qids[1], 0, True, 1000, 975),
                                          (2, qids[2], 1, False, 5000, 0)]),
        (("Bob", None, 950, 2, 1, 0), [(0, qids[0], 1, False, 4000, 0),
                                       (2, qids[2], 0, True, 2000, 950)]),
        (("Cyd", None, 925, 3, 1, 1), [(1, qids[1], 0, True, 3000, 925)]),
    ]  # fmt: skip

    # A reconnecting host still gets the link; players never see it.
    other_tab = socketio.test_client(flask_app, flask_test_client=host_http)
    state = other_tab.emit("host_join", {"code": host.code}, callback=True)["state"]
    assert (state["status"], state["saves_history"], state["report_url"]) == ("ended", True, url)
    ack = connect().emit("rejoin", {"code": host.code, "token": bob.token}, callback=True)
    assert set(ack["state"]) == PLAYER_STATE_KEYS
    assert "/history" not in str(ack)

    # Only the host may open the report.
    assert host_http.get(url).status_code == 200
    assert ana_http.get(url).status_code == 404

    # Nothing saves twice.
    assert host.emit("end", {}, callback=True) == {"ok": False, "error": "bad_state"}
    assert host.emit("next", {}, callback=True) == {"ok": False, "error": "bad_state"}
    assert count(flask_app, GameSession) == 1 and count(flask_app, GameAnswer) == 6


def test_game_ended_early_is_saved(flask_app, host, quiz, connect, clock):
    ana, bob = connect(), connect()
    join(ana, host.code, "Ana")
    join(bob, host.code, "Bob")
    clock.t = 2000.0
    host.emit("start", {}, callback=True)
    join(cyd := connect(), host.code, "Cyd")
    clock.t = 2002.0
    answer(ana, 0, 0)
    for sock in (host, ana, bob, cyd):
        sock.get_received()
    assert host.emit("end", {}, callback=True) == OK  # question 0 still open

    (game, people), = saved_games(flask_app)  # fmt: skip
    assert [name for name, _ in received(host)] == ["game_over", "game_saved"]
    assert (game.question_count, game.questions_played, game.player_count) == (3, 1, 3)
    qid = quiz["quiz"]["questions"][0]["id"]
    assert people == [
        (("Ana", None, 950, 1, 1, 0), [(0, qid, 0, True, 2000, 950)]),
        (("Bob", None, 0, 2, 0, 0), []),
        (("Cyd", None, 0, 2, 0, 1), []),
    ]


def test_logged_in_demo_game_is_saved_without_quiz_ids(flask_app, host_http, connect, clock):
    host = host_socket(flask_app, host_http, "/host")
    join(ana := connect(), host.code, "Ana")
    host.emit("start", {}, callback=True)
    clock.t += 1
    answer(ana, 0, 0)
    wait_for(host, "results")
    host.get_received()
    assert host.emit("end", {}, callback=True) == OK
    (game, people), = saved_games(flask_app)  # fmt: skip
    assert game.quiz_id is None and all(q.get("id") is None for q in game.quiz_snapshot)
    assert people[0][1][0][1] is None  # answers.question_id
    assert "game_saved" in inbox(host)


def test_logged_out_host_game_is_not_saved(flask_app, http, clean_db, connect, clock):
    host = host_socket(flask_app, http, "/host")
    assert host.state["saves_history"] is False
    join(ana := connect(), host.code, "Ana")
    host.emit("start", {}, callback=True)
    clock.t += 1
    answer(ana, 0, 0)
    wait_for(host, "results")
    host.get_received()
    assert host.emit("end", {}, callback=True) == OK
    assert "game_over" in (box := inbox(host)) and "game_saved" not in box
    assert count(flask_app, GameSession) == 0
    state = host.emit("host_join", {"code": host.code}, callback=True)["state"]
    assert (state["saves_history"], state["report_url"]) == (False, None)


def test_game_ended_in_the_lobby_is_not_saved(flask_app, host, connect):
    join(connect(), host.code, "Ana")
    host.get_received()
    assert host.emit("end", {}, callback=True) == OK
    assert "game_over" in (box := inbox(host)) and "game_saved" not in box
    assert count(flask_app, GameSession) == 0


def test_game_with_every_player_kicked_is_saved_empty(flask_app, host, connect):
    join(ana := connect(), host.code, "Ana")
    host.emit("start", {}, callback=True)
    host.emit("kick", {"player_id": ana.pid}, callback=True)
    assert host.emit("end", {}, callback=True) == OK
    (game, people), = saved_games(flask_app)  # fmt: skip
    assert (game.player_count, people) == (0, [])


def test_save_failure_still_ends_the_game(
    flask_app, host, host_http, quiz, connect, clock, monkeypatch, caplog
):
    real_save = history.save_game

    def broken(record):
        record["players"][0]["nickname"] = None  # NOT NULL: fails at commit, after the game row
        return real_save(record)

    monkeypatch.setattr(history, "save_game", broken)
    join(ana := connect(), host.code, "Ana")
    host.emit("start", {}, callback=True)
    clock.t += 1
    answer(ana, 0, 0)
    wait_for(host, "results")
    for sock in (host, ana):
        sock.get_received()
    with caplog.at_level(logging.ERROR, logger="app.sockets"):
        assert host.emit("end", {}, callback=True) == OK
    assert "could not save game" in caplog.text
    events = received(host)
    assert [name for name, _ in events] == ["game_over", "game_saved"]
    assert events[1][1] == {"report_url": None}
    assert "game_over" in inbox(ana)
    assert count(flask_app, GameSession) == 0 and count(flask_app, Participant) == 0
    state = host.emit("host_join", {"code": host.code}, callback=True)["state"]
    assert (state["status"], state["report_url"]) == ("ended", None)

    # The server and its database session keep working: the next game saves.
    monkeypatch.setattr(history, "save_game", real_save)
    second = host_socket(flask_app, host_http, f"/quizzes/{quiz['id']}/host")
    join(connect(), second.code, "Bob")
    second.emit("start", {}, callback=True)
    assert second.emit("end", {}, callback=True) == OK
    assert "game_saved" in inbox(second)
    (game, people), = saved_games(flask_app)  # fmt: skip
    assert game.join_code == second.code and people[0][0][0] == "Bob"

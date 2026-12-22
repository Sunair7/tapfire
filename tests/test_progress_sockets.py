"""`progress` over Socket.IO after a game ends, `already_joined`, and claiming the XP of a
live anonymous player (docs/CONTRACT.md section 10). Time is faked and question timers
are recorded, as in test_history_sockets.py."""

import hashlib

import pytest
from conftest import flashes, log_in
from sqlalchemy import select
from test_history_sockets import host_socket, received
from test_progress import account, badges_of, linked, unlinked
from test_quizzes import create, quiz_body
from test_sockets import REAL_TIMER, Clock, join, wait_for

from app import db, socketio, sockets
from app.i18n import t
from app.models import GameSession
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
def ana(make_user, host_id):
    return make_user("ana")


def logged_in(flask_app, user_id):
    return log_in(flask_app.test_client(), user_id)


@pytest.fixture
def host(flask_app, host_id):
    """A logged-in host's socket for a saved 3-question "science" quiz (option 0 is right)."""
    http = logged_in(flask_app, host_id)
    quiz = create(http, quiz_body(3))
    sock = host_socket(flask_app, http, f"/quizzes/{quiz['id']}/host")
    sock.http, sock.quiz_id = http, quiz["id"]
    return sock


@pytest.fixture
def connect(flask_app):
    """connect() -> anonymous player socket; connect(http) -> one with that client's login."""
    return lambda http=None: socketio.test_client(flask_app, flask_test_client=http)


def answer(sock, q, choice=0):
    assert sock.emit("answer", {"q": q, "choice": choice}, callback=True) == OK


def drain(*socks):
    for sock in socks:
        sock.get_received()


def rejoin(connect, code, token):
    ack = connect().emit("rejoin", {"code": code, "token": token}, callback=True)
    assert ack["ok"] is True, ack
    return ack["state"]


def sha(token):
    return hashlib.sha256(token.encode()).hexdigest()


def test_every_player_gets_progress_after_a_saved_game(
    flask_app, host, host_id, ana, connect, clock, make_user
):
    ana_sock = connect(logged_in(flask_app, ana))
    bob, cyd = connect(), connect()
    hana = connect(logged_in(flask_app, host_id))  # the host's own account, on a phone
    for sock, name in ((ana_sock, "Ana"), (bob, "Bob"), (cyd, "Cyd"), (hana, "Hana")):
        join(sock, host.code, name)

    clock.t = 2000.0
    assert host.emit("start", {}, callback=True) == OK
    clock.t = 2001.0
    answer(ana_sock, 0)  # 975 points: 19 XP
    clock.t = 2002.0
    answer(bob, 0)  # 950: 19 XP
    clock.t = 2003.0
    answer(cyd, 0)  # 925: 18 XP
    assert host.emit("reveal", {}, callback=True) == OK
    cyd.disconnect()  # offline when the game ends

    clock.t = 2100.0
    assert host.emit("next", {}, callback=True) == OK
    clock.t = 2101.0
    answer(ana_sock, 1)
    clock.t = 2103.0
    answer(bob, 1, 1)  # wrong
    clock.t = 2104.0
    answer(hana, 1)  # 900
    wait_for(host, "results")

    clock.t = 2200.0
    assert host.emit("next", {}, callback=True) == OK
    clock.t = 2201.0
    answer(ana_sock, 2)
    assert host.emit("reveal", {}, callback=True) == OK
    drain(host, ana_sock, bob, hana)

    clock.t = 2300.0
    assert host.emit("next", {}, callback=True) == OK  # past the last question

    assert [name for name, _ in received(host)] == ["game_over", "game_saved"]  # no progress
    # Ana: 3 x 19 + streak 5 + taking part 10 + 1st place 30, three answers under 2 s.
    ana_progress = linked(102, 0, 102, ["first_win", "speed_demon"])
    expected = {
        ana_sock: ana_progress,
        bob: unlinked(49, "anonymous", claimable=True),  # 19 + 10 + 2nd place 20
        hana: unlinked(0, "own_game"),
    }
    for sock, progress in expected.items():
        events = received(sock)
        assert [name for name, _ in events] == ["game_over", "progress"]
        assert events[1][1] == progress

    assert account(flask_app, ana)[:3] == (102, 2, 1)
    assert badges_of(flask_app, ana) == ["first_win", "speed_demon"]
    assert account(flask_app, host_id)[:3] == (0, 1, 0)
    with flask_app.app_context():
        game = db.session.scalars(select(GameSession)).one()
        assert game.category == "science"
        rows = [(p.nickname, p.user_id, p.xp_earned, p.claim_hash) for p in game.participants]
    assert rows == [
        ("Ana", ana, 102, None),
        ("Bob", None, 49, sha(bob.token)),
        ("Cyd", None, 38, sha(cyd.token)),  # 18 + 10 + 3rd place 10
        ("Hana", host_id, 0, None),
    ]

    # A phone that was offline gets its progress on rejoin; so does one that reloads.
    state = rejoin(connect, host.code, cyd.token)
    assert (state["status"], state["progress"]) == ("ended", unlinked(38, "anonymous", True))
    assert rejoin(connect, host.code, ana_sock.token)["progress"] == ana_progress
    # Nobody else's token or claim hash is in what a player or the host receives.
    assert cyd.token not in str(state) and sha(cyd.token) not in str(state)
    host_state = host.emit("host_join", {"code": host.code}, callback=True)["state"]
    for token in (ana_sock.token, bob.token, cyd.token):
        assert token not in str(host_state) and sha(token) not in str(host_state)

    # Bob signs up and keeps his XP with the token his page stored.
    bob_http = logged_in(flask_app, make_user("bob"))
    assert (
        bob_http.post("/claim", data={"token": bob.token}).headers["Location"] == "/profile#claimed"
    )
    assert flashes(bob_http) == [("success", t("flash.claimed", xp=49))]


def test_logged_out_host_sends_not_saved_to_logged_in_players(
    flask_app, http, clean_db, ana, connect, clock
):
    host = host_socket(flask_app, http, "/host")
    ana_sock = connect(logged_in(flask_app, ana))
    bob = connect()
    join(ana_sock, host.code, "Ana")
    join(bob, host.code, "Bob")
    host.emit("start", {}, callback=True)
    clock.t += 1
    answer(ana_sock, 0)
    answer(bob, 0)
    wait_for(host, "results")
    drain(host, ana_sock, bob)
    assert host.emit("end", {}, callback=True) == OK

    assert [name for name, _ in received(host)] == ["game_over"]
    assert [name for name, _ in received(bob)] == ["game_over"]
    assert received(ana_sock)[1] == ("progress", unlinked(0, "not_saved"))
    assert rejoin(connect, host.code, ana_sock.token)["progress"] == unlinked(0, "not_saved")
    assert rejoin(connect, host.code, bob.token)["progress"] is None
    assert account(flask_app, ana) == (0, 1, 0, None)


def test_game_ended_in_the_lobby_sends_no_progress(flask_app, http, clean_db, ana, connect):
    host = host_socket(flask_app, http, "/host")  # logged out
    ana_sock = connect(logged_in(flask_app, ana))
    join(ana_sock, host.code, "Ana")
    drain(ana_sock)
    assert host.emit("end", {}, callback=True) == OK
    assert [name for name, _ in received(ana_sock)] == ["game_over"]


def test_one_account_joins_a_game_once(flask_app, host, ana, connect):
    ana_http = logged_in(flask_app, ana)
    first = connect(ana_http)
    join(first, host.code, "Ana")
    second = connect(ana_http)
    ack = second.emit("join", {"code": host.code, "nickname": "Ana2"}, callback=True)
    assert ack == {"ok": False, "error": "already_joined"}
    # The same seat can still move to the other tab, and anonymous players are not limited.
    assert second.emit("rejoin", {"code": host.code, "token": first.token}, callback=True)["ok"]
    join(connect(), host.code, "Anon")
    # A different game is fine.
    other = host_socket(flask_app, logged_in(flask_app, ana), "/host")
    join(connect(ana_http), other.code, "Ana")


def test_save_failure_sends_no_progress_and_leaves_accounts_untouched(
    flask_app, host, ana, connect, clock, monkeypatch
):
    real_save = history.save_game

    def broken(record):
        # NOT NULL on answers.time_taken_ms: fails after the accounts were updated in the session.
        record["players"][-1]["answers"][0]["time_ms"] = None
        return real_save(record)

    monkeypatch.setattr(history, "save_game", broken)
    ana_sock, bob = connect(logged_in(flask_app, ana)), connect()
    join(ana_sock, host.code, "Ana")
    join(bob, host.code, "Bob")
    host.emit("start", {}, callback=True)
    clock.t += 1
    answer(ana_sock, 0)
    clock.t += 1
    answer(bob, 0)  # Bob is last: his answer breaks the save
    wait_for(host, "results")
    drain(host, ana_sock, bob)
    assert host.emit("end", {}, callback=True) == OK

    assert [name for name, _ in received(host)] == ["game_over", "game_saved"]
    # Logged-in players learn the game didn't count; anonymous ones get nothing to claim.
    assert [name for name, _ in received(ana_sock)] == ["game_over", "progress"]
    assert [name for name, _ in received(bob)] == ["game_over"]
    assert account(flask_app, ana) == (0, 1, 0, None)
    assert badges_of(flask_app, ana) == []
    assert rejoin(connect, host.code, ana_sock.token)["progress"]["reason"] == "not_saved"

    # The next game saves, and counts Ana's XP from 0.
    monkeypatch.setattr(history, "save_game", real_save)
    second = host_socket(flask_app, host.http, f"/quizzes/{host.quiz_id}/host")
    ana2 = connect(logged_in(flask_app, ana))
    join(ana2, second.code, "Ana")
    second.emit("start", {}, callback=True)
    clock.t += 1
    answer(ana2, 0)
    wait_for(second, "results")
    drain(ana2)
    assert second.emit("end", {}, callback=True) == OK
    (_, progress), = [e for e in received(ana2) if e[0] == "progress"]  # fmt: skip
    assert progress["before"]["xp"] == 0 and account(flask_app, ana)[0] == progress["xp_earned"]

"""Socket.IO handlers: the live game event flow (docs/CONTRACT.md section 3).

Game rules live in services/game_state.py. This module checks who is talking,
calls it, and broadcasts the results. The server owns the question timer.
"""

import logging
import re
import time
from functools import wraps

from flask import request, session
from flask_login import current_user
from flask_socketio import disconnect, join_room

from . import db, socketio
from .services import game_state as gs
from .services import rate_limit as rl
from .services.game_state import GameError

log = logging.getLogger(__name__)
CODE_RE = re.compile(r"[0-9]{6}")


def now():
    return time.monotonic()


def room(code):
    return f"game:{code}"


def host_room(code):
    return f"host:{code}"


def guarded(handler):
    """Rate-limit per socket, reject non-dict payloads, turn errors into error acks."""

    @wraps(handler)
    def wrapper(data=None, *_extra):
        if not rl.hit(rl.EVENT_PER_SOCKET, "event", request.sid):
            return {"ok": False, "error": "rate_limited"}
        if not isinstance(data, dict):
            return {"ok": False, "error": "invalid"}
        try:
            return handler(data)
        except GameError as e:
            return {"ok": False, "error": e.code}
        except Exception:
            log.exception("socket handler %s failed", handler.__name__)
            return {"ok": False, "error": "invalid"}

    return wrapper


def _lookup(code, knows_secret=lambda game: False):
    """Find a live game by code. Misses count toward the per-IP limit, so codes can't be
    discovered by guessing through join, rejoin or host_join. Someone who holds a secret of
    the game isn't guessing: a classmate's typos must not lock them out."""
    if not isinstance(code, str) or not CODE_RE.fullmatch(code):
        raise GameError("invalid")
    game = gs.get_game(code)
    if game and knows_secret(game):
        return game
    ip = request.remote_addr
    if not rl.allowed(rl.FAILED_CODE_PER_IP, "badcode", ip):
        raise GameError("rate_limited")
    if game is None:
        rl.hit(rl.FAILED_CODE_PER_IP, "badcode", ip)
        raise GameError("game_not_found")
    return game


def _host_game():
    ref = gs.lookup_sid(request.sid)
    if not ref or ref[1] != gs.HOST:
        raise GameError("not_host")
    game = gs.get_game(ref[0])
    if game is None:
        raise GameError("game_not_found")
    return game


def _player_game():
    ref = gs.lookup_sid(request.sid)
    if not ref or ref[1] == gs.HOST:
        raise GameError("not_joined")
    game = gs.get_game(ref[0])
    if game is None:
        raise GameError("game_not_found")
    return game, ref[1]


# ---- broadcasting and the timer ----


def _open_question(game, round_):
    socketio.emit("question", game.question_payload(now()), to=room(game.code))
    socketio.emit("answer_count", game.answer_count_payload(), to=host_room(game.code))
    delay = game.deadline - now() + gs.GRACE_MS / 1000
    socketio.start_background_task(_timer, game.code, round_, delay)


def _timer(code, round_, delay):
    game = gs.get_game(code)
    if game:
        # Wakes as soon as the question closes, so skipped questions leave no sleeping threads.
        game.closed.wait(max(0, delay))
        _close(code, round_)


def _close(code, round_):
    """Close the question if `round_` is still current; broadcast results once."""
    game = gs.get_game(code)
    results = game.close_question(round_, now()) if game else None
    if results:
        socketio.emit("results", results, to=room(code))
    return results


def _send_votes(game):
    """Live poll bars for the host (players see them at results)."""
    with game.lock:  # two votes at once must not send the older counts last
        votes = game.poll_votes()
        if votes:
            socketio.emit("poll_votes", votes, to=host_room(game.code))


def _roster_changed(game):
    """Someone joined, left, came back or was kicked: refresh the lobby and the answer count,
    and close the question if everyone still here has answered."""
    socketio.emit("lobby_update", game.lobby_payload(), to=room(game.code))
    round_, done = game.everyone_answered()
    if game.status == gs.QUESTION:
        socketio.emit("answer_count", game.answer_count_payload(), to=host_room(game.code))
        _send_votes(game)  # a kicked player's vote is gone
    if done:
        socketio.start_background_task(_close, game.code, round_)


def _release(sid):
    """Detach a socket from whatever it was bound to (a player goes offline)."""
    ref = gs.unbind_sid(sid)
    if not ref or ref[1] == gs.HOST:
        return
    game = gs.get_game(ref[0])
    if game and game.disconnect(ref[1], sid):
        _roster_changed(game)


def _enter(game, player):
    gs.bind_sid(request.sid, game.code, player.pid)
    if not socketio.server.manager.is_connected(request.sid, "/"):
        # Dropped while joining, before the disconnect handler could find this player.
        _release(request.sid)
        raise GameError("not_joined")
    join_room(room(game.code))
    _roster_changed(game)
    return {
        "ok": True,
        "player_id": player.pid,
        "token": player.token,
        "nickname": player.nickname,
        "state": game.player_state(player.pid, now()),
    }


# ---- host events ----


NOT_SAVED = {"xp_earned": 0, "reason": "not_saved", "claimable": False,
             "before": None, "after": None, "badges": [], "streak": None}  # fmt: skip


def _send_progress(game, payloads):
    for sid, payload in game.set_progress(payloads):
        socketio.emit("progress", payload, to=sid)


def _not_saved(game):
    _send_progress(game, {p.pid: NOT_SAVED for p in game.players.values() if p.user_id})


def _game_over(game):
    """Tell the room, then save the game (players never wait for the database)."""
    socketio.emit("game_over", game.final, to=room(game.code))
    record = game.record()
    if record is None:
        if game.host_user_id is None and game.q >= 0:  # tell logged-in players why: no XP
            _not_saved(game)
        return  # hosted while logged out, or ended before the first question
    from .services.history import save_game

    try:
        saved = save_game(record)
    except Exception:
        log.exception("could not save game %s", game.code)
        db.session.rollback()
        socketio.emit("game_saved", {"report_url": None}, to=host_room(game.code))
        _not_saved(game)
        return
    game.report_url = f"/history/{saved.id}"
    socketio.emit("game_saved", {"report_url": game.report_url}, to=host_room(game.code))
    _send_progress(
        game, {p["pid"]: pr for p, pr in zip(record["players"], saved.progress, strict=True)}
    )


@socketio.on("host_join")
@guarded
def host_join(data):
    hosted = session.get("host_tokens")
    game = _lookup(data.get("code"), lambda g: gs.is_host(g, hosted))
    if not gs.is_host(game, hosted):
        raise GameError("not_host")
    _release(request.sid)
    gs.bind_sid(request.sid, game.code, gs.HOST)
    join_room(room(game.code))
    join_room(host_room(game.code))
    return {"ok": True, "state": game.host_state(now())}


@socketio.on("start")
@guarded
def start(_data):
    game = _host_game()
    _open_question(game, game.start(now()))
    return {"ok": True}


@socketio.on("reveal")
@guarded
def reveal(_data):
    game = _host_game()
    if not _close(game.code, None):
        raise GameError("bad_state")
    return {"ok": True}


@socketio.on("next")
@guarded
def next_question(_data):
    game = _host_game()
    status, round_ = game.advance(now())
    if status == gs.QUESTION:
        _open_question(game, round_)
    else:
        _game_over(game)
    return {"ok": True}


@socketio.on("end")
@guarded
def end(_data):
    game = _host_game()
    game.end(now())
    _game_over(game)
    return {"ok": True}


@socketio.on("kick")
@guarded
def kick(data):
    game = _host_game()
    if not isinstance(data.get("player_id"), str):
        raise GameError("invalid")
    sid = game.kick(data["player_id"])
    if sid:
        gs.unbind_sid(sid)
        socketio.emit("kicked", {}, to=sid)
        disconnect(sid=sid)
    _roster_changed(game)
    return {"ok": True}


# ---- player events ----


@socketio.on("join")
@guarded
def join(data):
    if not rl.hit(rl.JOIN_PER_SOCKET, "join", request.sid):
        raise GameError("rate_limited")
    if gs.lookup_sid(request.sid):
        raise GameError("invalid")  # this socket is already in a game
    game = _lookup(data.get("code"))
    user_id = current_user.id if current_user.is_authenticated else None
    player = game.add_player(data.get("nickname"), request.sid, now(), user_id=user_id)
    return _enter(game, player)


@socketio.on("rejoin")
@guarded
def rejoin(data):
    if not rl.hit(rl.JOIN_PER_SOCKET, "join", request.sid):
        raise GameError("rate_limited")
    token = data.get("token")
    game = _lookup(data.get("code"), lambda g: g.player_by_token(token))
    _release(request.sid)
    player, old_sid = game.rejoin(token, request.sid, now())
    if old_sid and old_sid != request.sid:
        # Only one live socket per player: close the older tab or half-dead connection.
        gs.unbind_sid(old_sid)
        disconnect(sid=old_sid)
    return _enter(game, player)


@socketio.on("answer")
@guarded
def answer(data):
    game, pid = _player_game()
    q, choice = data.get("q"), data.get("choice")
    if type(q) is not int or type(choice) is not int:
        raise GameError("invalid")
    round_, everyone = game.submit_answer(pid, q, choice, now())
    socketio.emit("answer_count", game.answer_count_payload(), to=host_room(game.code))
    _send_votes(game)
    if everyone:
        # In a background task so this player's ack goes out before the results.
        socketio.start_background_task(_close, game.code, round_)
    return {"ok": True}


@socketio.on("disconnect")
def on_disconnect(_reason=None):
    _release(request.sid)

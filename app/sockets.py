"""Socket.IO handlers: the live game event flow (docs/CONTRACT.md section 3).

Game rules live in services/game_state.py. This module checks who is talking,
calls it, and broadcasts the results. The server owns the question timer.
"""

import time
from functools import wraps

from flask import request, session
from flask_socketio import disconnect, join_room

from . import socketio
from .services import game_state as gs
from .services import rate_limit as rl
from .services.game_state import GameError


def now():
    return time.monotonic()


def room(code):
    return f"game:{code}"


def host_room(code):
    return f"host:{code}"


def guarded(handler):
    """Rate-limit per socket, ignore non-dict payloads, turn GameError into an error ack."""

    @wraps(handler)
    def wrapper(data=None, *_extra):
        if not rl.hit(rl.EVENT_PER_SOCKET, "event", request.sid):
            return {"ok": False, "error": "rate_limited"}
        try:
            return handler(data if isinstance(data, dict) else {})
        except GameError as e:
            return {"ok": False, "error": e.code}

    return wrapper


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
    socketio.sleep(max(0, delay))
    _close(code, round_)


def _close(code, round_):
    """Close the question if `round_` is still current; broadcast results once."""
    game = gs.get_game(code)
    results = game.close_question(round_, now()) if game else None
    if results:
        socketio.emit("results", results, to=room(code))
    return results


def _close_if_everyone_answered(game):
    round_, done = game.everyone_answered()
    if done:
        socketio.start_background_task(_close, game.code, round_)


def _enter(game, player):
    gs.bind_sid(request.sid, game.code, player.pid)
    join_room(room(game.code))
    socketio.emit("lobby_update", game.lobby_payload(), to=room(game.code))
    return {
        "ok": True,
        "player_id": player.pid,
        "token": player.token,
        "nickname": player.nickname,
        "state": game.player_state(player.pid, now()),
    }


# ---- host events ----


@socketio.on("host_join")
@guarded
def host_join(data):
    game = gs.get_game(data.get("code"))
    if game is None:
        raise GameError("game_not_found")
    if not gs.is_host(game, session.get("host_tokens")):
        raise GameError("not_host")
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
        socketio.emit("game_over", game.final, to=room(game.code))
    return {"ok": True}


@socketio.on("end")
@guarded
def end(_data):
    game = _host_game()
    game.end(now())
    socketio.emit("game_over", game.final, to=room(game.code))
    return {"ok": True}


@socketio.on("kick")
@guarded
def kick(data):
    game = _host_game()
    sid = game.kick(data.get("player_id"))
    if sid:
        gs.unbind_sid(sid)
        socketio.emit("kicked", {}, to=sid)
        disconnect(sid=sid)
    socketio.emit("lobby_update", game.lobby_payload(), to=room(game.code))
    _close_if_everyone_answered(game)
    return {"ok": True}


# ---- player events ----


@socketio.on("join")
@guarded
def join(data):
    if not rl.hit(rl.JOIN_PER_SOCKET, "join", request.sid):
        raise GameError("rate_limited")
    if gs.lookup_sid(request.sid):
        raise GameError("invalid")  # this socket is already in a game
    ip = request.remote_addr
    if not rl.allowed(rl.FAILED_CODE_PER_IP, "badcode", ip):
        raise GameError("rate_limited")
    game = gs.get_game(data.get("code"))
    if game is None:
        rl.hit(rl.FAILED_CODE_PER_IP, "badcode", ip)
        raise GameError("game_not_found")
    player = game.add_player(data.get("nickname"), request.sid, now())
    return _enter(game, player)


@socketio.on("rejoin")
@guarded
def rejoin(data):
    if not rl.hit(rl.JOIN_PER_SOCKET, "join", request.sid):
        raise GameError("rate_limited")
    game = gs.get_game(data.get("code"))
    if game is None:
        raise GameError("game_not_found")
    player, old_sid = game.rejoin(data.get("token"), request.sid, now())
    if old_sid and old_sid != request.sid:
        gs.unbind_sid(old_sid)  # an older tab or dropped socket loses this player
    return _enter(game, player)


@socketio.on("answer")
@guarded
def answer(data):
    game, pid = _player_game()
    round_, everyone = game.submit_answer(pid, data.get("q"), data.get("choice"), now())
    socketio.emit("answer_count", game.answer_count_payload(), to=host_room(game.code))
    if everyone:
        # In a background task so this player's ack goes out before the results.
        socketio.start_background_task(_close, game.code, round_)
    return {"ok": True}


@socketio.on("disconnect")
def on_disconnect(_reason=None):
    ref = gs.unbind_sid(request.sid)
    if not ref or ref[1] == gs.HOST:
        return
    game = gs.get_game(ref[0])
    if game and game.disconnect(ref[1], request.sid):
        socketio.emit("lobby_update", game.lobby_payload(), to=room(game.code))
        _close_if_everyone_answered(game)

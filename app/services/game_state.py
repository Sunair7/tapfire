"""Live game state, kept in memory.

Everything about running games lives here, so it can move to Redis later
without touching sockets.py. This module has no Flask or Socket.IO imports:
callers pass `now` (time.monotonic() seconds) and do all the emitting.
Payload shapes follow docs/CONTRACT.md section 3.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime

from . import moderation
from .progression import is_poll
from .scoring import points_for

GRACE_MS = 500
ENDED_TTL = 30 * 60
IDLE_TTL = 2 * 60 * 60
HOST = "host"

LOBBY, QUESTION, RESULTS, ENDED = "lobby", "question", "results", "ended"


def utcnow():
    """Wall-clock time for saved history. Game timing uses the monotonic `now` instead."""
    return datetime.now(UTC)


class GameError(Exception):
    """A rejected action. `code` is one of the contract's error codes."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass
class Answer:
    choice: int
    correct: bool
    time_ms: int
    points: int


@dataclass
class Player:
    pid: str
    token: str
    nickname: str
    seq: int  # join order: the last tie-break
    first_q: int  # first question this player may answer (late joiners start later)
    sid: str | None = None
    score: int = 0
    answers: dict[int, Answer] = field(default_factory=dict)
    user_id: int | None = None  # logged-in player's account, for history and XP
    joined_at: datetime = field(default_factory=utcnow)

    @property
    def connected(self):
        return self.sid is not None

    @property
    def correct_ms(self):
        return sum(a.time_ms for a in self.answers.values() if a.correct)


class Game:
    def __init__(self, code, quiz, max_players, now, host_user_id=None, quiz_id=None):
        self.code = code
        self.host_user_id = host_user_id  # None: hosted while logged out, so not saved
        self.quiz_id = quiz_id
        self.started_at = None  # wall clock, set by start()
        self.report_url = None  # set by the socket layer once the game is saved
        self.progress: dict[str, dict] = {}  # pid -> `progress` payload, set after the save
        self.host_token = secrets.token_urlsafe(24)
        self.quiz = quiz
        self.questions = quiz["questions"]
        self.max_players = max_players
        self.status = LOBBY
        self.q = -1
        self.q_started = 0.0
        self.deadline = 0.0
        # Bumped on every open and close, so a timer from an earlier question does nothing.
        self.round = 0
        self.players: dict[str, Player] = {}
        self.last_results = None
        self.final = None
        self.ended_at = None
        self.touched = now
        self.lock = threading.RLock()
        self.closed = threading.Event()  # set when the open question closes
        self._seq = 0

    # ---- players ----

    def add_player(self, raw_nickname, sid, now, user_id=None):
        name = moderation.normalize_nickname(raw_nickname)
        if name is None:
            raise GameError("nickname_invalid")
        if moderation.is_blocked(name):
            raise GameError("nickname_blocked")
        with self.lock:
            if self.status == ENDED:
                raise GameError("game_over")
            gone = None
            if len(self.players) >= self.max_players:
                # A full lobby gives away the seat of someone who left, or one client could
                # fill it and walk off. After the start a seat holds a score, so it stays.
                if self.status == LOBBY:
                    gone = next((p for p in self.players.values() if not p.connected), None)
                if gone is None:
                    raise GameError("game_full")
            if any(p.nickname.casefold() == name.casefold() for p in self.players.values()):
                raise GameError("nickname_taken")
            if user_id is not None and any(p.user_id == user_id for p in self.players.values()):
                raise GameError("already_joined")  # one account, one player: XP counts once
            if gone:
                del self.players[gone.pid]
            pid = secrets.token_hex(4)
            while pid in self.players:
                pid = secrets.token_hex(4)
            self._seq += 1
            first_q = 0 if self.status == LOBBY else self.q + 1
            player = Player(pid, secrets.token_urlsafe(24), name, self._seq, first_q, sid)
            player.user_id = user_id
            self.players[pid] = player
            self.touched = now
            return player

    def player_by_token(self, token):
        """The player holding this secret token, or None (also for a kicked player)."""
        if not isinstance(token, str) or not token.isascii():
            return None
        given = token.encode()
        with self.lock:
            return next(
                (p for p in self.players.values() if hmac.compare_digest(p.token.encode(), given)),
                None,
            )

    def rejoin(self, token, sid, now):
        """Attach a new socket to an existing player. Returns (player, previous sid)."""
        with self.lock:
            player = self.player_by_token(token)
            if player is None:
                raise GameError("token_invalid")
            old_sid, player.sid = player.sid, sid
            self.touched = now
            return player, old_sid

    def disconnect(self, pid, sid):
        """Mark a player offline. False if that socket was already replaced."""
        with self.lock:
            player = self.players.get(pid)
            if player is None or player.sid != sid:
                return False
            player.sid = None
            return True

    def kick(self, pid):
        """Remove a player for good. Returns their socket id (or None if offline)."""
        with self.lock:
            player = self.players.pop(pid, None) if isinstance(pid, str) else None
            if player is None:
                raise GameError("player_not_found")
            return player.sid

    # ---- flow ----

    def start(self, now):
        """Host pressed Start. Returns the round of the opened question."""
        with self.lock:
            if self.status != LOBBY or not any(p.connected for p in self.players.values()):
                raise GameError("bad_state")
            self.started_at = utcnow()
            return self._open_next(now)

    def advance(self, now):
        """Host pressed Next after results. Returns (QUESTION, round) or (ENDED, None)."""
        with self.lock:
            if self.status != RESULTS:
                raise GameError("bad_state")
            if self.q + 1 < len(self.questions):
                return QUESTION, self._open_next(now)
            self._end(now)
            return ENDED, None

    def end(self, now):
        with self.lock:
            if self.status == ENDED:
                raise GameError("bad_state")
            self._end(now)

    def submit_answer(self, pid, q, choice, now):
        """Record one answer. Returns (round, everyone_answered)."""
        with self.lock:
            player = self.players.get(pid)
            if player is None:
                raise GameError("not_joined")
            if self.status != QUESTION or self.q < player.first_q:
                raise GameError("not_open")
            if type(q) is not int or q != self.q:
                raise GameError("wrong_question")
            question = self.questions[self.q]
            if type(choice) is not int or not 0 <= choice < len(question["options"]):
                raise GameError("invalid_choice")
            if self.q in player.answers:
                raise GameError("duplicate")
            if now > self.deadline + GRACE_MS / 1000:
                raise GameError("late")
            limit_ms = question["time_limit"] * 1000
            time_ms = min(int((now - self.q_started) * 1000), limit_ms)
            if is_poll(question):  # a vote: never right or wrong, no points
                correct, points = False, 0
            else:
                correct = choice in question["correct"]
                points = points_for(question["points"], time_ms, limit_ms, correct)
            player.answers[self.q] = Answer(choice, correct, time_ms, points)
            player.score += points
            self.touched = now
            return self.round, self._all_answered()

    def everyone_answered(self):
        """Returns (round, True) when the open question can close early."""
        with self.lock:
            return self.round, self.status == QUESTION and self._all_answered()

    def close_question(self, round_, now):
        """Close the open question and return ResultsPayload.

        Returns None if it is already closed, or if `round_` is from an earlier
        question. Pass round_=None to close whatever is open (host "reveal").
        """
        with self.lock:
            if self.status != QUESTION or (round_ is not None and round_ != self.round):
                return None
            self.status = RESULTS
            self.closed.set()
            self.round += 1
            self.touched = now
            self.last_results = self._results_payload()
            return self.last_results

    def _open_next(self, now):
        self.q += 1
        self.status = QUESTION
        self.closed = threading.Event()
        self.round += 1
        self.q_started = now
        self.deadline = now + self.questions[self.q]["time_limit"]
        self.touched = now
        return self.round

    def _end(self, now):
        self.status = ENDED
        self.closed.set()
        self.round += 1
        self.ended_at = now
        self.touched = now
        played = self.questions[: self.q + 1]
        self.final = {
            "total": len(self.questions),
            "standings": self._standings(),
            "poll_only": bool(played) and all(is_poll(q) for q in played),
        }

    def _tally(self):
        """(answered, eligible) for the open question. Offline players who answered still count."""
        eligible = [
            p
            for p in self.players.values()
            if p.first_q <= self.q and (p.connected or self.q in p.answers)
        ]
        answered = sum(self.q in p.answers for p in eligible)
        return answered, len(eligible)

    def _all_answered(self):
        answered, eligible = self._tally()
        return eligible > 0 and answered == eligible

    # ---- payloads ----

    def lobby_payload(self):
        with self.lock:
            players = sorted(self.players.values(), key=lambda p: p.seq)
            return {
                "players": [
                    {"id": p.pid, "nickname": p.nickname, "connected": p.connected} for p in players
                ],
                "count": sum(p.connected for p in players),
                "max": self.max_players,
            }

    def question_payload(self, now):
        with self.lock:
            question = self.questions[self.q]
            return {
                "q": self.q,
                "total": len(self.questions),
                "type": question.get("type", "mc"),
                "text": question["text"],
                "options": list(question["options"]),
                "time_limit_ms": question["time_limit"] * 1000,
                "remaining_ms": max(0, int((self.deadline - now) * 1000)),
                "points": 0 if is_poll(question) else question["points"],
            }

    def poll_votes(self):
        """{"q", "counts"} while a poll is open (live bars for the host), else None."""
        with self.lock:
            if self.status != QUESTION or not is_poll(self.questions[self.q]):
                return None
            return {"q": self.q, "counts": self._counts()}

    def answer_count_payload(self):
        with self.lock:
            answered, eligible = self._tally()
            return {"answered": answered, "eligible": eligible}

    def standings(self):
        with self.lock:
            return self._standings()

    def _ranked(self):
        """[(rank, player)] best first. Equal score and correct-answer time share a rank."""
        ranked = sorted(self.players.values(), key=lambda p: (-p.score, p.correct_ms, p.seq))
        out, prev_key, rank = [], None, 0
        for position, p in enumerate(ranked, 1):
            key = (p.score, p.correct_ms)
            if key != prev_key:
                rank, prev_key = position, key
            out.append((rank, p))
        return out

    def _standings(self):
        rows = []
        for rank, p in self._ranked():
            last = p.answers.get(self.q)
            rows.append(
                {
                    "id": p.pid,
                    "nickname": p.nickname,
                    "score": p.score,
                    "rank": rank,
                    "last_points": last.points if last else 0,
                    "last_correct": bool(last and last.correct),
                    "answered_last": last is not None,
                    "correct_count": sum(a.correct for a in p.answers.values()),
                    "connected": p.connected,
                }
            )
        return rows

    def _counts(self):
        counts = [0] * len(self.questions[self.q]["options"])
        for p in self.players.values():
            answer = p.answers.get(self.q)
            if answer:
                counts[answer.choice] += 1
        return counts

    def _results_payload(self):
        question = self.questions[self.q]
        counts = self._counts()
        answered, eligible = self._tally()
        return {
            "q": self.q,
            "total": len(self.questions),
            "is_last": self.q == len(self.questions) - 1,
            "correct": None if is_poll(question) else list(question["correct"]),
            "counts": counts,
            "answered": answered,
            "eligible": eligible,
            "standings": self._standings(),
        }

    def host_state(self, now):
        with self.lock:
            open_ = self.status == QUESTION
            votes = self.poll_votes()
            return {
                "status": self.status,
                "code": self.code,
                "q": self.q,
                "total": len(self.questions),
                "quiz_title": self.quiz["title"],
                "lobby": self.lobby_payload(),
                # Also during results, so a reconnecting host can redraw the options.
                "question": self.question_payload(now)
                if self.status in (QUESTION, RESULTS)
                else None,
                "answer_count": self.answer_count_payload() if open_ else None,
                "votes": votes and votes["counts"],  # live poll bars for a reconnecting host
                "results": self.last_results if self.status == RESULTS else None,
                "final": self.final if self.status == ENDED else None,
                "saves_history": self.host_user_id is not None,
                "report_url": self.report_url,
            }

    def record(self):
        """GameRecord (docs/CONTRACT.md section 9) for the database, or None if this game
        is not saved: still running, hosted while logged out, or ended before any question."""
        with self.lock:
            if self.status != ENDED or self.host_user_id is None or self.q < 0:
                return None
            return {
                "code": self.code,
                "quiz_id": self.quiz_id,
                "host_user_id": self.host_user_id,
                "title": self.quiz["title"],
                "category": self.quiz.get("category"),
                "questions": [dict(q) for q in self.questions],
                "questions_played": self.q + 1,
                "started_at": self.started_at,
                "ended_at": utcnow(),
                "players": [
                    {
                        "pid": p.pid,
                        "nickname": p.nickname,
                        "user_id": p.user_id,
                        # Lets an anonymous player claim this game's XP after signing up.
                        "claim_hash": None
                        if p.user_id is not None
                        else hashlib.sha256(p.token.encode()).hexdigest(),
                        "score": p.score,
                        "rank": rank,
                        "correct_count": sum(a.correct for a in p.answers.values()),
                        "joined_at": p.joined_at,
                        "first_q": p.first_q,
                        "answers": [
                            {
                                "q": q,
                                "choice": a.choice,
                                "correct": a.correct,
                                "time_ms": a.time_ms,
                                "points": a.points,
                            }
                            for q, a in sorted(p.answers.items())
                        ],
                    }
                    for rank, p in self._ranked()
                ],
            }

    def player_state(self, pid, now):
        with self.lock:
            player = self.players[pid]
            open_ = self.status == QUESTION
            # Also during results, so a reloaded page can name the options and mark the pick.
            seen = self.status in (QUESTION, RESULTS) and player.first_q <= self.q
            mine = player.answers.get(self.q) if seen else None
            answered = open_ and mine is not None
            return {
                "status": self.status,
                "q": self.q,
                "total": len(self.questions),
                # Without the open question's points: they would give away the answer early.
                "score": player.score - (mine.points if answered else 0),
                "answered": answered,
                "choice": mine and mine.choice,
                "question": self.question_payload(now) if seen else None,
                "results": self.last_results if self.status == RESULTS else None,
                "final": self.final if self.status == ENDED else None,
                "progress": self.progress.get(pid),
            }

    def set_progress(self, payloads):
        """Keep each player's `progress` ({pid: payload}); returns [(sid, payload)] to send
        now. Players who are offline get theirs in PlayerState when they rejoin."""
        with self.lock:
            self.progress.update(payloads)
            return [
                (self.players[pid].sid, payload)
                for pid, payload in payloads.items()
                if pid in self.players and self.players[pid].sid
            ]


def is_host(game, hosted):
    """True if the session's saved [code, token] pairs include this game's token."""
    pairs = hosted if isinstance(hosted, list) else []
    token = next(
        (p[1] for p in pairs if isinstance(p, list) and len(p) == 2 and p[0] == game.code), None
    )
    return isinstance(token, str) and hmac.compare_digest(token.encode(), game.host_token.encode())


# ---- registry: live games and which socket belongs to whom ----

_games: dict[str, Game] = {}
_sids: dict[str, tuple[str, str]] = {}  # sid -> (code, player id or HOST)
_lock = threading.Lock()


def create_game(quiz, max_players, now, host_user_id=None, quiz_id=None):
    with _lock:
        _purge(now)
        code = f"{secrets.randbelow(10**6):06d}"
        while code in _games:
            code = f"{secrets.randbelow(10**6):06d}"
        game = Game(code, quiz, max_players, now, host_user_id, quiz_id)
        _games[code] = game
        return game


def get_game(code):
    return _games.get(code) if isinstance(code, str) else None


def bind_sid(sid, code, who):
    with _lock:
        _sids[sid] = (code, who)


def lookup_sid(sid):
    return _sids.get(sid)


def unbind_sid(sid):
    with _lock:
        return _sids.pop(sid, None)


def reset():
    """Drop every game. For tests."""
    with _lock:
        _games.clear()
        _sids.clear()


def _purge(now):
    for code, game in list(_games.items()):
        ended_long_ago = game.ended_at is not None and now - game.ended_at > ENDED_TTL
        if ended_long_ago or now - game.touched > IDLE_TTL:
            del _games[code]
    for sid, (code, _who) in list(_sids.items()):
        if code not in _games:
            del _sids[sid]

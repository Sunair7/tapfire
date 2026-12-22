"""Saved games: write a GameRecord, build reports, CSV and dashboard numbers
(docs/CONTRACT.md section 9); XP, badges, claims, profiles and the leaderboard (section 10);
per-quiz analytics (section 11)."""

import hashlib
import threading
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from sqlalchemy import case, cast, func, insert, select

from .. import db
from ..i18n import t
from ..models import (
    QUESTION_FIELDS,
    Badge,
    GameAnswer,
    GameSession,
    Participant,
    Quiz,
    User,
    UserBadge,
    utcnow,
)
from .progression import (
    BADGES,
    current_streak,
    game_badges,
    games_badges,
    is_poll,
    level_info,
    next_streak,
    title_for,
    xp_for,
)

CLAIM_WINDOW = timedelta(hours=24)
# shortcut: a process-wide lock keeps two saves or claims for the same user from losing XP
# (SQLite ignores FOR UPDATE); the app runs one process by design. Several processes need the
# row locks below to do that job, so PostgreSQL.
_progress_lock = threading.Lock()

CSV_COLUMNS = ("rank", "nickname", "score", "correct", "answered", "accuracy", "avg_time")


def ratio(n, d):
    """n / d rounded half up to a whole number (n, d >= 0); None if d is 0."""
    return (2 * n + d) // (2 * d) if d else None


def pct(n, d):
    return ratio(100 * n, d)


def progress(
    xp_earned, reason=None, claimable=False, before=None, after=None, badges=(), streak=None
):
    """A `progress` payload for one player (section 10)."""
    return {
        "xp_earned": xp_earned,
        "reason": reason,
        "claimable": claimable,
        "before": before,
        "after": after,
        "badges": list(badges),
        "streak": streak,
    }


def _locked_users(ids):
    """{id: User} read fresh and locked for update (the session may hold stale copies)."""
    if not ids:
        return {}
    query = (
        select(User)
        .where(User.id.in_(ids))
        .order_by(User.id)  # same lock order in every transaction: no deadlocks
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {user.id: user for user in db.session.scalars(query)}


def _apply_progress(game, linked):
    """Add one game to each linked player's account: XP, level, daily streak (day = the game's
    UTC date) and badges they do not have yet. `linked` is [(user, player dict, xp)]; the
    participants must already carry their user_id. Returns their payloads in the same order."""
    ids = [user.id for user, _, _ in linked]
    games = dict(
        db.session.execute(
            select(Participant.user_id, func.count())
            .join(Participant.session)
            .where(
                Participant.user_id.in_(ids),
                GameSession.host_id != Participant.user_id,
                Participant.xp_earned > 0,  # answered at least one question
            )
            .group_by(Participant.user_id)
        ).all()
    )
    owned = set(
        db.session.execute(
            select(UserBadge.user_id, Badge.code)
            .join(UserBadge.badge)
            .where(UserBadge.user_id.in_(ids))
        ).all()
    )
    badge_ids = dict(db.session.execute(select(Badge.code, Badge.id)).all())
    day = game.ended_at.astimezone(UTC).date()
    payloads = []
    for user, player, xp in linked:
        before = level_info(user.xp)
        user.xp += xp
        after = level_info(user.xp)
        user.level = after["level"]
        if xp:  # a counted game: joining without answering keeps no streak alive
            user.daily_streak, user.last_played_on = next_streak(
                user.daily_streak, user.last_played_on, day
            )
        earned = game_badges(player, game.quiz_snapshot, game.questions_played, game.player_count)
        earned += games_badges(games.get(user.id, 0))
        # `in badge_ids`: a code added to BADGES without its migration must not lose the game.
        new = [c for c in BADGES if c in earned and c in badge_ids and (user.id, c) not in owned]
        db.session.add_all(
            UserBadge(
                user_id=user.id,
                badge_id=badge_ids[code],
                game_session_id=game.id,
                awarded_at=game.ended_at,
            )
            for code in new
        )
        streak = current_streak(user.daily_streak, user.last_played_on, day)
        payloads.append(progress(xp, before=before, after=after, badges=new, streak=streak))
    return payloads


def save_game(record):
    """Add the finished game and all its rows in one transaction, with each linked player's
    XP, streak and badges. Sets `game.progress`: one payload per record player, in order."""
    with _progress_lock:
        return _save_game(record)


def _save_game(record):
    questions = record["questions"]
    played = record["questions_played"]
    host_id = record["host_user_id"]
    players = record["players"]
    users = _locked_users({p["user_id"] for p in players} - {None, host_id})
    quiz_id = record["quiz_id"]
    # The quiz may have been deleted mid-game; a dangling id would fail the FK on PostgreSQL.
    if quiz_id is not None and db.session.get(Quiz, quiz_id) is None:
        quiz_id = None
    game = GameSession(
        quiz_id=quiz_id,
        host_id=record["host_user_id"],
        join_code=record["code"],
        status="ended",
        title=record["title"],
        category=record.get("category"),
        quiz_snapshot=questions,
        question_count=len(questions),
        questions_played=played,
        player_count=len(players),
        started_at=record["started_at"],
        ended_at=record["ended_at"],
    )
    payloads, linked = [], []  # linked: (payload index, user, player, xp)
    for p in players:
        user_id, claim_hash = p["user_id"], None
        if user_id is not None and user_id == host_id:
            xp, payload = 0, progress(0, reason="own_game")
        else:
            xp = xp_for(p, questions, played, len(players))
            if user_id in users:
                linked.append((len(payloads), users[user_id], p, xp))
                payload = None  # filled in by _apply_progress below
            else:
                # Anonymous, or an account deleted mid-game: saved anonymous, not claimable.
                if user_id is None and xp:
                    claim_hash = p.get("claim_hash")
                user_id = None
                payload = progress(xp, reason="anonymous", claimable=claim_hash is not None)
        payloads.append(payload)
        game.participants.append(
            Participant(
                user_id=user_id,
                nickname=p["nickname"],
                score=p["score"],
                rank=p["rank"],
                correct_count=p["correct_count"],
                first_question=p["first_q"],
                answerable=sum(not is_poll(q) for q in questions[p["first_q"] : played]),
                xp_earned=xp,
                claim_hash=claim_hash,
                joined_at=p["joined_at"],
            )
        )
    db.session.add(game)
    db.session.flush()  # participant ids, for the answers below
    if linked:
        done = _apply_progress(game, [(user, p, xp) for _, user, p, xp in linked])
        for (i, *_), payload in zip(linked, done, strict=True):
            payloads[i] = payload
    # Up to 60 players x 50 questions: one bulk INSERT instead of 3,000 ORM inserts, so the
    # host's ack is not held up.
    rows = [
        {
            "participant_id": participant.id,
            "question_index": a["q"],
            "question_id": questions[a["q"]].get("id"),
            "choice": a["choice"],
            "correct": a["correct"],
            "time_taken_ms": a["time_ms"],
            "points_awarded": a["points"],
        }
        for participant, p in zip(game.participants, players, strict=True)
        for a in p["answers"]
    ]
    if rows:
        db.session.execute(insert(GameAnswer), rows)
    db.session.commit()
    game.progress = payloads  # plain attribute: commit expires only the mapped columns
    return game


def _claim_hash(token):
    """sha256 hex of a rejoin token, or None if it cannot be one."""
    if isinstance(token, str) and token.isascii() and 0 < len(token) <= 64:
        return hashlib.sha256(token.encode()).hexdigest()
    return None


def _pending(token, lock=False):
    """The unclaimed participant row for this rejoin token, if its game ended in the last
    24 hours."""
    claim_hash = _claim_hash(token)
    if claim_hash is None:
        return None
    query = (
        select(Participant)
        .join(Participant.session)
        .where(
            Participant.claim_hash == claim_hash,
            Participant.user_id.is_(None),
            GameSession.ended_at >= utcnow() - CLAIM_WINDOW,
        )
    )
    if lock:
        query = query.with_for_update(of=Participant).execution_options(populate_existing=True)
    return db.session.scalars(query).first()


def pending_claim_xp(token):
    """XP a pending claim would add (for the signup and login pages), or None."""
    participant = _pending(token)
    return participant.xp_earned if participant else None


def claim(user, token):
    """Link an anonymous player's saved game to `user` and add its progress. Returns the
    `progress` payload, or None if there is nothing to claim: unknown or used token, game over
    24 hours old, the user hosted it, or the user already played in it."""
    with _progress_lock:
        participant = _pending(token, lock=True)
        if participant is None:
            return None
        game = participant.session
        already_in = db.session.scalar(
            select(Participant.id).filter_by(session_id=game.id, user_id=user.id).limit(1)
        )
        if game.host_id == user.id or already_in is not None:
            return None
        user = _locked_users({user.id}).get(user.id)
        if user is None:
            return None
        participant.user_id = user.id
        participant.claim_hash = None
        db.session.flush()  # counted games include this one
        player = {
            "rank": participant.rank,
            "score": participant.score,
            "first_q": participant.first_question,
            "answers": [
                {
                    "q": a.question_index,
                    "correct": a.correct,
                    "time_ms": a.time_taken_ms,
                    "points": a.points_awarded,
                }
                for a in participant.answers
            ],
        }
        [payload] = _apply_progress(game, [(user, player, participant.xp_earned)])
        db.session.commit()
        return payload


def build_report(game):
    """Report from the saved rows. Load participants and their answers with selectinload
    first, or this runs one query per participant."""
    played = game.questions_played
    players = game.participants
    polls = {i for i, q in enumerate(game.quiz_snapshot) if is_poll(q)}
    standings = []
    for p in players:
        times = [a.time_taken_ms for a in p.answers if a.question_index not in polls]
        standings.append(
            {
                "rank": p.rank,
                "nickname": p.nickname,
                "score": p.score,
                "correct_count": p.correct_count,
                "answered": len(times),
                "accuracy": pct(sum(a.correct for a in p.answers), p.answerable),
                "avg_ms": ratio(sum(times), len(times)),
                "has_account": p.user_id is not None,
            }
        )

    by_question = [[] for _ in range(played)]
    for p in players:
        for a in p.answers:
            if a.question_index < played:
                by_question[a.question_index].append(a)

    questions = []
    hardest = None
    total_correct = total_eligible = 0
    for i, q in enumerate(game.quiz_snapshot):
        q = {"type": "mc", **q}  # games saved before polls existed have no type
        info = {"index": i, **{k: q[k] for k in QUESTION_FIELDS}}
        if i >= played:
            questions.append({**info, "played": False})
            continue
        answers = by_question[i]
        eligible = sum(p.first_question <= i for p in players)
        correct = sum(a.correct for a in answers)
        counts = [0] * len(q["options"])
        for a in answers:
            if isinstance(a.choice, int) and 0 <= a.choice < len(counts):
                counts[a.choice] += 1
        info.update(
            played=True,
            counts=counts,
            no_answer=eligible - len(answers),
            answered=len(answers),
            correct_pct=None if is_poll(q) else pct(correct, eligible),
            avg_ms=ratio(sum(a.time_taken_ms for a in answers), len(answers)),
        )
        questions.append(info)
        if is_poll(q):
            continue
        total_correct += correct
        total_eligible += eligible
        if eligible and (
            hardest is None or info["correct_pct"] < questions[hardest]["correct_pct"]
        ):
            hardest = i

    return {
        "summary": {
            "players": len(players),
            "questions_played": played,
            "question_count": game.question_count,
            "avg_score": ratio(sum(p.score for p in players), len(players)),
            "accuracy": pct(total_correct, total_eligible),
        },
        "standings": standings,
        "questions": questions,
        "hardest": hardest,
    }


def _cell(value):
    text = "" if value is None else str(value)
    # Spreadsheets run cells starting with these as formulas.
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


def csv_rows(game):
    """Standings as CSV rows, header first. Load answers as for build_report."""
    rows = [[t(f"csv.{c}") for c in CSV_COLUMNS]]
    for s in build_report(game)["standings"]:
        avg_s = None if s["avg_ms"] is None else f"{s['avg_ms'] / 1000:.1f}"
        row = [s["rank"], s["nickname"], s["score"], s["correct_count"], s["answered"]]
        rows.append([_cell(v) for v in (*row, s["accuracy"], avg_s)])
    return rows


def host_stats(user_id):
    games, players = db.session.execute(
        select(
            func.count(GameSession.id), func.coalesce(func.sum(GameSession.player_count), 0)
        ).filter_by(host_id=user_id, host_deleted_at=None)
    ).one()
    quizzes = db.session.scalar(select(func.count(Quiz.id)).filter_by(owner_id=user_id))
    return {"quizzes": quizzes, "games": games, "players": players}


def play_counts(user_id):
    rows = db.session.execute(
        select(GameSession.quiz_id, func.count(GameSession.id), func.max(GameSession.ended_at))
        .filter(
            GameSession.host_id == user_id,
            GameSession.quiz_id.is_not(None),
            GameSession.host_deleted_at.is_(None),
        )
        .group_by(GameSession.quiz_id)
    )
    return {quiz_id: {"count": n, "last_played": last} for quiz_id, n, last in rows}


def quiz_stats(quiz):
    """Analytics over the owner's saved games of this quiz, without deleted reports. Always
    the same few queries: the database groups the answers per game, question and choice."""
    mine = (
        GameSession.quiz_id == quiz.id,
        GameSession.host_id == quiz.owner_id,
        GameSession.host_deleted_at.is_(None),
    )
    games = db.session.execute(
        select(
            GameSession.id,
            GameSession.quiz_snapshot,
            GameSession.questions_played,
            GameSession.player_count,
            GameSession.ended_at,
        ).where(*mine)
    ).all()

    joined = defaultdict(list)  # game id: [(first question, players)]
    total_correct = total_answerable = 0
    for game_id, first, players, correct, answerable in db.session.execute(
        select(
            Participant.session_id,
            Participant.first_question,
            func.count(),
            func.sum(Participant.correct_count),
            func.sum(Participant.answerable),
        )
        .join(Participant.session)
        .where(*mine)
        .group_by(Participant.session_id, Participant.first_question)
    ):
        joined[game_id].append((first, players))
        total_correct += correct
        total_answerable += answerable

    answered = defaultdict(list)  # (game id, question id): [(choice, answers, correct, ms)]
    choice = cast(GameAnswer.choice, db.String)  # PostgreSQL cannot group by a json column
    for game_id, question_id, *row in db.session.execute(
        select(
            Participant.session_id,
            GameAnswer.question_id,
            choice,
            func.count(),
            func.sum(case((GameAnswer.correct, 1), else_=0)),
            func.sum(GameAnswer.time_taken_ms),
        )
        .join(GameAnswer.participant)
        .join(Participant.session)
        .where(*mine)
        .group_by(Participant.session_id, GameAnswer.question_id, choice)
    ):
        answered[game_id, question_id].append(row)

    # Where each question stood in each game's own copy of the quiz.
    places = [
        (g.id, {q.get("id"): (i, q) for i, q in enumerate(g.quiz_snapshot[: g.questions_played])})
        for g in games
    ]
    questions = []
    for q in quiz.to_game_dict()["questions"]:
        answers = correct = eligible = ms = 0
        votes = {str(k): 0 for k in range(len(q["options"]))}
        for game_id, place in places:
            i, old = place.get(q["id"], (None, None))
            # Votes are not wrong answers, nor answers votes, if the host switched the type.
            if old is None or is_poll(old) != is_poll(q):
                continue
            eligible += sum(players for first, players in joined[game_id] if first <= i)
            for picked, n, right, time in answered[game_id, q["id"]]:
                answers += n
                correct += right
                ms += time
                if picked in votes and old["options"] == q["options"]:
                    votes[picked] += n
        questions.append(
            {
                "id": q["id"],
                "type": q["type"],
                "text": q["text"],
                "options": q["options"],
                "answers": answers,
                "correct_pct": None if is_poll(q) else pct(correct, eligible),
                "avg_ms": ratio(ms, answers),
                "votes": list(votes.values()) if is_poll(q) else None,
            }
        )
    ranked = sorted(
        (q for q in questions if q["answers"] and not is_poll(q)), key=lambda q: q["correct_pct"]
    )
    return {
        "games": len(games),
        "players": sum(g.player_count for g in games),
        "accuracy": pct(total_correct, total_answerable),
        "last_played": max((g.ended_at for g in games), default=None),
        "hardest": [q["id"] for q in ranked[:3]],
        "questions": questions,
    }


def _counted(user_id):
    """Conditions for a user's counted games: saved games they played with their account, did
    not host, and answered at least one question in (taking part alone earns XP, so xp > 0).
    Join Participant to GameSession first."""
    return Participant.user_id == user_id, GameSession.host_id != user_id, Participant.xp_earned > 0


def profile_stats(user):
    counted = _counted(user.id)
    games, wins, correct, answerable = db.session.execute(
        select(
            func.count(Participant.id),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (Participant.rank == 1)
                            & (Participant.score > 0)
                            & (GameSession.player_count >= 2),
                            1,
                        )
                    )
                ),
                0,
            ),
            func.coalesce(func.sum(Participant.correct_count), 0),
            func.coalesce(func.sum(Participant.answerable), 0),
        )
        .join(Participant.session)
        .where(*counted)
    ).one()
    by_category = db.session.execute(
        select(
            GameSession.category,
            func.sum(Participant.correct_count),
            func.sum(Participant.answerable),
        )
        .join(Participant.session)
        .where(*counted, GameSession.category.is_not(None))
        .group_by(GameSession.category)
        .having(func.sum(Participant.answerable) >= 5)
    ).all()
    best = sorted(
        (
            {"category": category, "accuracy": pct(n, d), "questions": d}
            for category, n, d in by_category
        ),
        key=lambda c: (-c["accuracy"], -c["questions"], c["category"]),
    )[:3]
    recent = db.session.execute(
        select(
            GameSession.title,
            Participant.rank,
            GameSession.player_count,
            Participant.score,
            Participant.xp_earned,
            GameSession.ended_at,
        )
        .join(Participant.session)
        .where(*counted)
        .order_by(GameSession.ended_at.desc(), GameSession.id.desc())
        .limit(5)
    ).all()
    return {
        "games": games,
        "wins": wins,
        "accuracy": pct(correct, answerable),
        "best_categories": best,
        "recent": [r._asdict() for r in recent],
    }


def _month_totals(year, month):
    """Subquery (user_id, xp): XP from counted games that ended in this UTC month."""
    start = datetime(year, month, 1, tzinfo=UTC)
    end = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)
    return (
        select(Participant.user_id, func.sum(Participant.xp_earned).label("xp"))
        .join(Participant.session)
        .where(
            GameSession.ended_at >= start,
            GameSession.ended_at < end,
            GameSession.host_id != Participant.user_id,
        )
        .group_by(Participant.user_id)
        .subquery()
    )


def monthly_leaderboard(year, month, limit=50):
    """Most XP this UTC month. Equal XP shares a rank (1, 1, 3); ties list by username."""
    totals = _month_totals(year, month)
    rows = db.session.execute(
        select(User.id, User.username, User.level, totals.c.xp)
        .join(totals, totals.c.user_id == User.id)
        .where(totals.c.xp > 0)
        .order_by(totals.c.xp.desc(), func.lower(User.username), User.id)
        .limit(limit)
    ).all()
    board, rank, prev = [], 0, None
    for position, (user_id, username, level, xp) in enumerate(rows, 1):
        if xp != prev:
            rank, prev = position, xp
        board.append(
            {
                "rank": rank,
                "user_id": user_id,
                "username": username,
                "level": level,
                "title": title_for(level),
                "xp": xp,
            }
        )
    return board


def monthly_rank(user, year, month):
    """{rank, xp} for this user this UTC month, or None if they earned no XP in it."""
    totals = _month_totals(year, month)
    xp = db.session.scalar(select(totals.c.xp).where(totals.c.user_id == user.id))
    if not xp:
        return None
    above = db.session.scalar(select(func.count()).select_from(totals).where(totals.c.xp > xp))
    return {"rank": above + 1, "xp": xp}

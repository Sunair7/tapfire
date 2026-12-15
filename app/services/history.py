"""Saved games: write a GameRecord, build reports, CSV and dashboard numbers
(docs/CONTRACT.md section 9)."""

from sqlalchemy import func, insert, select

from .. import db
from ..i18n import t
from ..models import QUESTION_FIELDS, GameAnswer, GameSession, Participant, Quiz

CSV_COLUMNS = ("rank", "nickname", "score", "correct", "answered", "accuracy", "avg_time")


def ratio(n, d):
    """n / d rounded half up to a whole number (n, d >= 0); None if d is 0."""
    return (2 * n + d) // (2 * d) if d else None


def pct(n, d):
    return ratio(100 * n, d)


def save_game(record):
    """Add the finished game and all its rows in one transaction."""
    questions = record["questions"]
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
        quiz_snapshot=questions,
        question_count=len(questions),
        questions_played=record["questions_played"],
        player_count=len(record["players"]),
        started_at=record["started_at"],
        ended_at=record["ended_at"],
        participants=[
            Participant(
                user_id=p["user_id"],
                nickname=p["nickname"],
                score=p["score"],
                rank=p["rank"],
                correct_count=p["correct_count"],
                first_question=p["first_q"],
                joined_at=p["joined_at"],
            )
            for p in record["players"]
        ],
    )
    db.session.add(game)
    db.session.flush()  # participant ids, for the answers below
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
        for participant, p in zip(game.participants, record["players"], strict=True)
        for a in p["answers"]
    ]
    if rows:
        db.session.execute(insert(GameAnswer), rows)
    db.session.commit()
    return game


def build_report(game):
    """Report from the saved rows. Load participants and their answers with selectinload
    first, or this runs one query per participant."""
    played = game.questions_played
    players = game.participants
    standings = []
    for p in players:
        times = [a.time_taken_ms for a in p.answers]
        standings.append(
            {
                "rank": p.rank,
                "nickname": p.nickname,
                "score": p.score,
                "correct_count": p.correct_count,
                "answered": len(p.answers),
                "accuracy": pct(sum(a.correct for a in p.answers), played - p.first_question),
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
            correct_pct=pct(correct, eligible),
            avg_ms=ratio(sum(a.time_taken_ms for a in answers), len(answers)),
        )
        questions.append(info)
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
        ).filter_by(host_id=user_id)
    ).one()
    quizzes = db.session.scalar(select(func.count(Quiz.id)).filter_by(owner_id=user_id))
    return {"quizzes": quizzes, "games": games, "players": players}


def play_counts(user_id):
    rows = db.session.execute(
        select(GameSession.quiz_id, func.count(GameSession.id), func.max(GameSession.ended_at))
        .filter(GameSession.host_id == user_id, GameSession.quiz_id.is_not(None))
        .group_by(GameSession.quiz_id)
    )
    return {quiz_id: {"count": n, "last_played": last} for quiz_id, n, last in rows}

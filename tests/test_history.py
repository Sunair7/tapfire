"""Saved games: history service, report numbers, CSV and the history pages
(docs/CONTRACT.md section 9). Games are saved from hand-made GameRecords; the
socket flow that builds real ones is in test_history_sockets.py."""

import csv
import io
from datetime import UTC, datetime, timedelta

import pytest
from conftest import flashes, log_in
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from test_quizzes import count, create, quiz_body

from app import db
from app.i18n import t
from app.models import GameAnswer, GameSession, Participant, Quiz
from app.services.history import (
    build_report,
    csv_rows,
    host_stats,
    pct,
    play_counts,
    ratio,
    save_game,
)

T0 = datetime(2026, 12, 15, 20, 0, tzinfo=UTC)


def question(i, n_options=2, qid=None):
    return {
        "id": qid,
        "text": f"Q{i}?",
        "options": [f"o{k}" for k in range(n_options)],
        "correct": [0],
        "time_limit": 20,
        "points": 1000,
    }


def answer(q, choice, ms, points=0):
    """Option 0 is always the right one."""
    return {"q": q, "choice": choice, "correct": choice == 0, "time_ms": ms, "points": points}


def player(nickname, rank, *answers, first_q=0, user_id=None):
    return {
        "nickname": nickname,
        "user_id": user_id,
        "score": sum(a["points"] for a in answers),
        "rank": rank,
        "correct_count": sum(a["correct"] for a in answers),
        "joined_at": T0,
        "first_q": first_q,
        "answers": list(answers),
    }


def record(host_id, players=(), n_questions=2, played=None, **over):
    rec = {
        "code": "123456",
        "quiz_id": None,
        "host_user_id": host_id,
        "title": "Space Trivia",
        "questions": [question(i) for i in range(n_questions)],
        "started_at": T0 - timedelta(minutes=5),
        "ended_at": T0,
        "players": list(players),
    }
    rec.update(over)
    rec["questions_played"] = len(rec["questions"]) if played is None else played
    return rec


def crowd(n):
    return [player(f"P{i}", i + 1) for i in range(n)]


def save(flask_app, rec):
    with flask_app.app_context():
        return save_game(rec).id


def loaded(game_id):
    return db.session.scalars(
        select(GameSession)
        .filter_by(id=game_id)
        .options(selectinload(GameSession.participants).selectinload(Participant.answers))
    ).one()


def report_of(flask_app, game_id):
    with flask_app.app_context():
        return build_report(loaded(game_id))


@pytest.fixture
def host_id(make_user):
    return make_user("hana")


@pytest.fixture
def other_id(make_user):
    return make_user("otto")


@pytest.fixture
def client(flask_app, host_id):
    return log_in(flask_app.test_client(), host_id)


# ---- save_game ---------------------------------------------------------------------------


def test_save_game_writes_every_row(flask_app, host_id):
    rec = record(
        host_id,
        [
            player("Ana", 1, answer(0, 0, 1000, 975), user_id=host_id),
            player("Bob", 2, answer(0, 1, 2000)),
        ],
        questions=[question(0, qid=40), question(1, qid=None)],
        played=1,
    )
    gid = save(flask_app, rec)
    with flask_app.app_context():
        game = loaded(gid)
        assert (game.host_id, game.quiz_id, game.join_code, game.status) == (
            host_id,
            None,
            "123456",
            "ended",
        )
        assert game.quiz_snapshot == rec["questions"]
        assert (game.question_count, game.questions_played, game.player_count) == (2, 1, 2)
        assert (game.started_at, game.ended_at) == (rec["started_at"], rec["ended_at"])
        assert game.ended_at.tzinfo is not None
        rows = [
            (p.nickname, p.user_id, p.score, p.rank, p.correct_count, p.first_question, p.xp_earned)
            for p in game.participants
        ]
        assert rows == [("Ana", host_id, 975, 1, 1, 0, 0), ("Bob", None, 0, 2, 0, 0, 10)]
        a = game.participants[0].answers[0]
        assert (a.question_index, a.question_id, a.choice, a.correct) == (0, 40, 0, True)
        assert (a.time_taken_ms, a.points_awarded) == (1000, 975)


def test_save_game_drops_a_quiz_deleted_mid_game(flask_app, host_id):
    gid = save(flask_app, record(host_id, quiz_id=999))
    with flask_app.app_context():
        assert db.session.get(GameSession, gid).quiz_id is None


# ---- build_report ------------------------------------------------------------------------


def test_ratio_and_pct_round_half_up():
    assert [ratio(n, 2) for n in (1, 3, 5)] == [1, 2, 3]  # 0.5, 1.5, 2.5 all go up
    assert (pct(1, 8), pct(1, 3), pct(2, 3), pct(0, 5), pct(3, 3)) == (13, 33, 67, 0, 100)
    assert ratio(5, 0) is None and pct(0, 0) is None


def test_report_numbers(flask_app, host_id):
    players = [
        player(
            "Ana",
            1,
            answer(0, 0, 1000, 975),
            answer(1, 0, 2000, 950),
            answer(2, 1, 3001),
            user_id=host_id,
        ),
        player("Cy", 2, answer(2, 0, 1000, 975), first_q=2),  # joined during question 1
        player("Bob", 3, answer(0, 1, 1500)),
    ]
    gid = save(flask_app, record(host_id, players, n_questions=4, played=3))
    report = report_of(flask_app, gid)

    assert report["summary"] == {
        "players": 3,
        "questions_played": 3,
        "question_count": 4,
        "avg_score": 967,  # 2900 / 3
        "accuracy": 43,  # 3 correct of 7 chances
    }
    assert report["standings"] == [
        {
            "rank": 1,
            "nickname": "Ana",
            "score": 1925,
            "correct_count": 2,
            "answered": 3,
            "accuracy": 67,
            "avg_ms": 2000,
            "has_account": True,
        },
        {
            "rank": 2,
            "nickname": "Cy",
            "score": 975,
            "correct_count": 1,
            "answered": 1,
            "accuracy": 100,  # 1 of the 1 question Cy could answer
            "avg_ms": 1000,
            "has_account": False,
        },
        {
            "rank": 3,
            "nickname": "Bob",
            "score": 0,
            "correct_count": 0,
            "answered": 1,
            "accuracy": 0,
            "avg_ms": 1500,
            "has_account": False,
        },
    ]
    base = [
        {"index": i, "type": "mc", **{k: v for k, v in question(i).items() if k != "id"}}
        for i in range(4)
    ]
    assert report["questions"] == [
        {**base[0], "played": True, "counts": [1, 1], "no_answer": 0, "answered": 2,
         "correct_pct": 50, "avg_ms": 1250},
        {**base[1], "played": True, "counts": [1, 0], "no_answer": 1, "answered": 1,
         "correct_pct": 50, "avg_ms": 2000},
        # Cy could answer this one: 3 eligible. 4001 / 2 rounds half up.
        {**base[2], "played": True, "counts": [1, 1], "no_answer": 1, "answered": 2,
         "correct_pct": 33, "avg_ms": 2001},
        {**base[3], "played": False},
    ]  # fmt: skip
    assert report["hardest"] == 2


def test_hardest_tie_goes_to_the_earliest_question(flask_app, host_id):
    players = [
        player("Ana", 1, answer(0, 0, 1000, 975), answer(1, 1, 1000), answer(2, 0, 1000, 975)),
        player("Bob", 2, answer(0, 1, 1000), answer(1, 0, 1000, 975), answer(2, 0, 1000, 975)),
    ]
    report = report_of(flask_app, save(flask_app, record(host_id, players, n_questions=3)))
    assert [q["correct_pct"] for q in report["questions"]] == [50, 50, 100]
    assert report["hardest"] == 0


def test_report_of_a_game_with_nobody_left(flask_app, host_id):
    report = report_of(flask_app, save(flask_app, record(host_id, [], n_questions=2, played=1)))
    assert report["summary"] == {
        "players": 0,
        "questions_played": 1,
        "question_count": 2,
        "avg_score": None,
        "accuracy": None,
    }
    assert report["standings"] == []
    first, second = report["questions"]
    assert (first["played"], first["counts"], first["answered"], first["no_answer"]) == (
        True,
        [0, 0],
        0,
        0,
    )
    assert first["correct_pct"] is None and first["avg_ms"] is None
    unplayed = {k: v for k, v in question(1).items() if k != "id"}
    assert second == {"index": 1, "type": "mc", **unplayed, "played": False}
    assert report["hardest"] is None


def test_player_without_answers_has_no_avg_ms(flask_app, host_id):
    gid = save(flask_app, record(host_id, [player("Ana", 1)]))
    (row,) = report_of(flask_app, gid)["standings"]
    assert (row["answered"], row["accuracy"], row["avg_ms"]) == (0, 0, None)


# ---- csv_rows ----------------------------------------------------------------------------


def test_csv_rows(flask_app, host_id):
    players = [
        player("=1+2", 1, answer(0, 0, 4300, 900), answer(1, 0, 4880, 1000)),
        player("-Ana", 2, answer(0, 0, 4300, 900)),
        player("+Bob", 3, answer(1, 1, 10000)),
        player("@Cy", 3),
        player("Dee", 3, first_q=2),  # joined during the last question: nothing to answer
    ]
    gid = save(flask_app, record(host_id, players))
    with flask_app.app_context():
        rows = csv_rows(loaded(gid))
    assert rows == [
        ["Rank", "Nickname", "Score", "Correct", "Answered", "Accuracy (%)",
         "Average answer time (s)"],
        ["1", "'=1+2", "1900", "2", "2", "100", "4.6"],
        ["2", "'-Ana", "900", "1", "1", "50", "4.3"],
        ["3", "'+Bob", "0", "0", "1", "0", "10.0"],
        ["3", "'@Cy", "0", "0", "0", "0", ""],
        ["3", "Dee", "0", "0", "0", "", ""],
    ]  # fmt: skip


# ---- host_stats and play_counts ----------------------------------------------------------


def test_host_stats_and_play_counts(flask_app, client, host_id, other_id):
    quiz_a = create(client, quiz_body(title="Quiz A"))["id"]
    quiz_b = create(client, quiz_body(title="Quiz B"))["id"]
    other = log_in(flask_app.test_client(), other_id)
    quiz_o = create(other, quiz_body(title="Quiz O"))["id"]
    later = T0 + timedelta(hours=1)
    save(flask_app, record(host_id, crowd(3), quiz_id=quiz_a, ended_at=T0))
    save(flask_app, record(host_id, crowd(2), quiz_id=quiz_a, ended_at=later))
    save(flask_app, record(host_id, crowd(4), quiz_id=quiz_b, ended_at=T0))
    save(flask_app, record(host_id, crowd(1), quiz_id=None, ended_at=later))  # the demo quiz
    save(flask_app, record(other_id, crowd(9), quiz_id=quiz_o, ended_at=later))

    with flask_app.app_context():
        assert host_stats(host_id) == {"quizzes": 2, "games": 4, "players": 10}
        assert host_stats(other_id) == {"quizzes": 1, "games": 1, "players": 9}
        assert host_stats(other_id + 100) == {"quizzes": 0, "games": 0, "players": 0}
        counts = play_counts(host_id)
        assert counts == {
            quiz_a: {"count": 2, "last_played": later},
            quiz_b: {"count": 1, "last_played": T0},
        }
        assert counts[quiz_a]["last_played"].tzinfo is not None
        assert play_counts(other_id + 100) == {}


# ---- pages: login and ownership ----------------------------------------------------------


@pytest.mark.parametrize("path", ["/history", "/history/1", "/history/1/results.csv"])
def test_pages_redirect_to_login(http, clean_db, path):
    resp = http.get(path)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login?next=" + path.replace("/", "%2F")


def test_delete_redirects_to_login(http, clean_db):
    resp = http.post("/history/1/delete")
    assert resp.status_code == 302 and resp.headers["Location"] == "/login?next=%2Fquizzes"


@pytest.mark.parametrize(
    "method, suffix", [("get", ""), ("get", "/results.csv"), ("post", "/delete")]
)
def test_other_hosts_game_is_404(flask_app, client, other_id, method, suffix):
    theirs = save(flask_app, record(other_id, crowd(2)))
    assert getattr(client, method)(f"/history/{theirs}{suffix}").status_code == 404
    assert getattr(client, method)(f"/history/{theirs + 1}{suffix}").status_code == 404
    assert count(flask_app, GameSession) == 1 and count(flask_app, Participant) == 2


def test_delete_needs_post(flask_app, client, host_id):
    gid = save(flask_app, record(host_id))
    assert client.get(f"/history/{gid}/delete").status_code == 405


# ---- list page ---------------------------------------------------------------------------


def test_list_paginates_newest_first(flask_app, client, host_id, other_id, rendered):
    ids = [save(flask_app, record(host_id, ended_at=T0 + timedelta(minutes=i))) for i in range(45)]
    save(flask_app, record(other_id, ended_at=T0 + timedelta(days=1)))
    newest_first = ids[::-1]

    def page(query=""):
        assert client.get(f"/history{query}").status_code == 200
        name, ctx = rendered[-1]
        assert name == "history/list.html"
        p = ctx["page"]
        return p.page, p.pages, p.total, [g.id for g in p.items]

    assert page() == (1, 3, 45, newest_first[:20])
    assert page("?page=2") == (2, 3, 45, newest_first[20:40])
    assert page("?page=3") == (3, 3, 45, newest_first[40:])
    for bad in ("0", "-1", "abc", ""):
        assert page(f"?page={bad}")[0] == 1
    assert page("?page=999") == (3, 3, 45, newest_first[40:])
    assert page("?per_page=100")[3] == newest_first[:20]


def test_empty_list(client, rendered):
    html = client.get("/history?page=5").get_data(as_text=True)
    assert rendered[-1][1]["page"].items == []
    assert t("history.empty_heading") in html


def test_list_shows_winner_and_ended_early(flask_app, client, host_id):
    save(flask_app, record(host_id, [player("Ana", 1, answer(0, 0, 1000, 975))], played=1))
    html = client.get("/history").get_data(as_text=True)
    assert "Ana" in html and t("history.points", score="975") in html
    assert t("history.ended_early", played=1, total=2) in html


# ---- report page -------------------------------------------------------------------------


def test_report_page(flask_app, client, host_id, rendered):
    players = [player("Ana", 1, answer(0, 0, 1000, 975), user_id=host_id), player("Bob", 2)]
    gid = save(flask_app, record(host_id, players))
    resp = client.get(f"/history/{gid}")
    assert resp.status_code == 200
    name, ctx = rendered[-1]
    assert name == "history/report.html"
    assert ctx["game"].id == gid
    assert ctx["report"] == report_of(flask_app, gid)
    html = resp.get_data(as_text=True)
    assert f"/history/{gid}/results.csv" in html and f"/history/{gid}/delete" in html
    assert "None" not in html


def test_report_page_of_a_game_with_nobody_left(flask_app, client, host_id):
    gid = save(flask_app, record(host_id, [], played=1))
    resp = client.get(f"/history/{gid}")
    assert resp.status_code == 200
    assert t("report.no_players") in resp.get_data(as_text=True)


def test_report_page_late_joiner_with_nothing_to_answer(flask_app, client, host_id):
    players = [player("Ana", 1, answer(0, 0, 1000, 975)), player("Dee", 2, first_q=1)]
    gid = save(flask_app, record(host_id, players, played=1))
    resp = client.get(f"/history/{gid}")
    assert resp.status_code == 200
    assert "None" not in resp.get_data(as_text=True)


XSS = "<script>alert(1)</script>"


def test_user_text_is_escaped_on_history_pages(flask_app, client, host_id):
    questions = [{**question(0), "text": XSS, "options": ["<b>a</b>", "b"]}]
    rec = record(host_id, [player(XSS[:16], 1)], title=XSS, questions=questions)
    gid = save(flask_app, rec)
    for path in ("/history", f"/history/{gid}", "/quizzes"):
        html = client.get(path).get_data(as_text=True)
        assert "<script>alert(1)" not in html and "<b>a</b>" not in html, path
        assert "&lt;script&gt;alert(1)" in html, path


# ---- CSV ---------------------------------------------------------------------------------


def test_csv_download(flask_app, client, host_id):
    ended = datetime(2026, 12, 15, 23, 59, tzinfo=UTC)
    rec = record(host_id, [player("Zoë", 1, answer(0, 0, 4300, 900))], code="042517")
    rec["ended_at"] = ended
    gid = save(flask_app, rec)
    resp = client.get(f"/history/{gid}/results.csv")
    assert resp.status_code == 200
    assert resp.mimetype == "text/csv" and resp.mimetype_params["charset"] == "utf-8"
    assert resp.headers["Content-Disposition"] == (
        'attachment; filename="tapfire-042517-2026-12-15.csv"'
    )
    body = resp.get_data()
    assert body.startswith(b"\xef\xbb\xbf")  # UTF-8 BOM for Excel
    rows = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
    with flask_app.app_context():
        assert rows == csv_rows(loaded(gid))
    assert rows[1] == ["1", "Zoë", "900", "1", "1", "50", "4.3"]


# ---- delete ------------------------------------------------------------------------------


def test_delete_hides_the_report_but_keeps_the_rows(flask_app, client, host_id):
    players = [player("Ana", 1, answer(0, 0, 1000, 975), answer(1, 0, 1000, 975))]
    gone = save(flask_app, record(host_id, players))
    kept = save(flask_app, record(host_id, [player("Bob", 1, answer(0, 1, 1000))]))
    resp = client.post(f"/history/{gone}/delete")
    assert resp.status_code == 302 and resp.headers["Location"] == "/history"
    assert flashes(client) == [("success", t("flash.game_deleted"))]
    with flask_app.app_context():
        # Players' XP, stats and leaderboard places come from these rows, so they stay.
        assert db.session.get(GameSession, gone).host_deleted_at is not None
        assert db.session.get(GameSession, kept).host_deleted_at is None
        assert len(db.session.scalars(select(GameAnswer)).all()) == 3
        assert host_stats(host_id)["games"] == 1
    for path in (f"/history/{gone}", f"/history/{gone}/results.csv"):
        assert client.get(path).status_code == 404
    assert client.post(f"/history/{gone}/delete").status_code == 404
    assert f"/history/{gone}" not in client.get("/history").get_data(as_text=True)


# ---- My quizzes dashboard ----------------------------------------------------------------


def test_quiz_list_context(flask_app, client, host_id, other_id, rendered):
    quiz = create(client, quiz_body())["id"]
    ids = [
        save(flask_app, record(host_id, crowd(2), quiz_id=quiz, ended_at=T0 + timedelta(hours=i)))
        for i in range(7)
    ]
    save(flask_app, record(other_id, crowd(5), ended_at=T0 + timedelta(days=1)))
    html = client.get("/quizzes").get_data(as_text=True)
    ctx = rendered[-1][1]
    assert ctx["stats"] == {"quizzes": 1, "games": 7, "players": 14}
    assert [g.id for g in ctx["recent_games"]] == ids[::-1][:5]
    assert ctx["play_counts"] == {quiz: {"count": 7, "last_played": T0 + timedelta(hours=6)}}
    assert t("dash.played_other", count=7) in html and "/history" in html


def test_quiz_list_without_games(client, rendered):
    client.get("/quizzes")
    ctx = rendered[-1][1]
    assert ctx["stats"] == {"quizzes": 0, "games": 0, "players": 0}
    assert ctx["recent_games"] == [] and ctx["play_counts"] == {}


# ---- snapshots outlive the quiz ----------------------------------------------------------


def snapshot_record(flask_app, host_id, quiz_id):
    with flask_app.app_context():
        game = db.session.get(Quiz, quiz_id).to_game_dict()
    return record(
        host_id,
        [player("Ana", 1, answer(0, 0, 1000, 975))],
        quiz_id=quiz_id,
        title=game["title"],
        questions=game["questions"],
    )


def test_deleting_the_quiz_keeps_its_games(flask_app, client, host_id):
    quiz = create(client, quiz_body(2, title="Gone soon"))["id"]
    rec = snapshot_record(flask_app, host_id, quiz)
    gid = save(flask_app, rec)
    assert client.post(f"/quizzes/{quiz}/delete").status_code == 302
    with flask_app.app_context():
        game = db.session.get(GameSession, gid)
        assert game.quiz_id is None and game.quiz_snapshot == rec["questions"]
    resp = client.get(f"/history/{gid}")
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "Gone soon" in html and "Question 0?" in html
    assert t("report.quiz_gone") in html and f"/quizzes/{quiz}/host" not in html
    assert client.get(f"/history/{gid}/results.csv").status_code == 200


def test_editing_the_quiz_does_not_change_the_report(flask_app, client, host_id):
    data = create(client, quiz_body(2))
    rec = snapshot_record(flask_app, host_id, data["id"])
    gid = save(flask_app, rec)
    before = report_of(flask_app, gid)
    edited = data["quiz"]
    edited["title"] = "Renamed"
    edited["questions"][0]["text"] = "Rewritten?"
    edited["questions"].pop()
    assert client.post(f"/quizzes/{data['id']}", json=edited).status_code == 200
    assert report_of(flask_app, gid) == before
    with flask_app.app_context():
        game = db.session.get(GameSession, gid)
        assert game.title == "Space Trivia" and game.quiz_snapshot == rec["questions"]
    html = client.get(f"/history/{gid}").get_data(as_text=True)
    assert "Question 0?" in html and "Question 1?" in html and "Rewritten?" not in html


def test_history_list_loads_winners_without_n_plus_1(flask_app, client, host_id):
    from sqlalchemy import event

    players = [player(f"P{i}", 1 if i < 2 else i, answer(0, 0, 1000, 975)) for i in range(30)]
    for _ in range(20):
        save(flask_app, record(host_id, players, played=1))
    statements = []
    with flask_app.app_context():
        engine = db.engine
    listen = lambda *a: statements.append(a[2])  # noqa: E731
    event.listen(engine, "before_cursor_execute", listen)
    try:
        html = client.get("/history").get_data(as_text=True)
    finally:
        event.remove(engine, "before_cursor_execute", listen)
    assert "P0" in html  # tied winners: the first one by id is shown
    selects = [s for s in statements if s.lstrip().upper().startswith("SELECT")]
    assert len(selects) <= 5, selects


def test_save_game_writes_answers_in_one_insert(flask_app, host_id):
    from sqlalchemy import event

    players = [
        player(f"P{i}", i + 1, *[answer(q, 0, 1000, 975) for q in range(50)]) for i in range(60)
    ]
    rec = record(host_id, players, n_questions=50, played=50)
    statements = []
    with flask_app.app_context():
        engine = db.engine
        listen = lambda *a: statements.append(a[2])  # noqa: E731
        event.listen(engine, "before_cursor_execute", listen)
        try:
            game = save_game(rec)
            assert db.session.scalar(select(db.func.count(GameAnswer.id))) == 3000
            assert game.player_count == 60
        finally:
            event.remove(engine, "before_cursor_execute", listen)
    answer_inserts = [s for s in statements if s.lstrip().upper().startswith("INSERT INTO ANSWERS")]
    assert len(answer_inserts) <= 3, len(answer_inserts)


def test_datetimes_are_stored_as_utc(flask_app, host_id):
    from datetime import timezone

    plus_two = timezone(timedelta(hours=2))
    rec = record(host_id, [], played=1)
    rec["ended_at"] = datetime(2026, 12, 16, 0, 30, tzinfo=plus_two)
    with flask_app.app_context():
        gid = save_game(rec).id
        db.session.expire_all()
        ended = db.session.get(GameSession, gid).ended_at
    assert ended == datetime(2026, 12, 15, 22, 30, tzinfo=UTC)
    assert ended.utcoffset() == timedelta(0)

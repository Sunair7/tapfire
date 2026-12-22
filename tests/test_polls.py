"""Poll questions outside the live game: editor rules, saved results and per-quiz analytics
(docs/CONTRACT.md section 11). Live votes are in test_game_state.py and test_sockets.py."""

import pytest
from conftest import log_in
from test_history import answer, player, question, record, report_of, save
from test_quizzes import create, quiz_body
from test_quizzes import question as quiz_question

from app import db
from app.models import GameSession, Quiz, User, utcnow
from app.services.history import profile_stats, quiz_stats
from app.services.quiz_rules import validate_quiz


def poll(i, qid=None, n_options=2):
    return {**question(i, n_options, qid), "type": "poll", "correct": None, "points": 0}


def vote(q, choice, ms=1000):
    return {**answer(q, choice, ms), "correct": False}


@pytest.fixture
def host_id(make_user):
    return make_user("hana")


@pytest.fixture
def client(flask_app, host_id):
    return log_in(flask_app.test_client(), host_id)


# ---- editor ------------------------------------------------------------------------------


def test_a_poll_ignores_the_right_answer_and_points():
    body = quiz_body(questions=[quiz_question(type="poll", correct=[9], points=7)])
    clean, errors = validate_quiz(body)
    assert errors == []
    q = clean["questions"][0]
    assert (q["type"], q["correct"], q["points"]) == ("poll", None, 0)


@pytest.mark.parametrize("bad", ["survey", "", None, 1, ["poll"], {}])
def test_unknown_question_types_are_refused(bad):
    clean, errors = validate_quiz(quiz_body(questions=[quiz_question(type=bad)]))
    assert clean is None and [e["path"] for e in errors] == ["questions.0.type"]


def test_a_poll_survives_saving_and_switching_back(flask_app, client):
    data = create(client, quiz_body(questions=[quiz_question(type="poll"), quiz_question()]))
    first, second = data["quiz"]["questions"]
    assert (first["type"], first["correct"], first["points"]) == ("poll", None, 0)
    assert second["type"] == "mc"
    body = {**data["quiz"], "questions": [{**first, "type": "mc", "correct": [1], "points": 500}]}
    saved = client.post(f"/quizzes/{data['id']}", json=body).get_json()["quiz"]["questions"]
    assert [(q["id"], q["type"], q["correct"], q["points"]) for q in saved] == [
        (first["id"], "mc", [1], 500)
    ]


# ---- saved games -------------------------------------------------------------------------


def test_polls_stay_out_of_report_accuracy_and_hardest(flask_app, host_id):
    players = [
        player("Ana", 1, vote(0, 1), answer(1, 0, 1000, 975), answer(2, 0, 1000, 975)),
        player("Bob", 2, vote(0, 1), answer(1, 0, 2000, 950), answer(2, 1, 1000)),
        player("Cy", 3, vote(0, 0)),
    ]
    rec = record(host_id, players, questions=[poll(0), question(1), question(2)])
    report = report_of(flask_app, save(flask_app, rec))
    first = report["questions"][0]
    assert (first["type"], first["counts"], first["correct_pct"]) == ("poll", [1, 2], None)
    assert [
        (r["correct_count"], r["answered"], r["accuracy"], r["avg_ms"]) for r in report["standings"]
    ] == [
        (2, 2, 100, 1000),
        (1, 2, 50, 1500),
        (0, 0, 0, None),  # only voted
    ]
    assert report["summary"]["accuracy"] == 50  # 3 of 6, the poll left out
    assert report["hardest"] == 2


def test_a_poll_only_game_earns_nothing_and_does_not_count(flask_app, host_id, make_user):
    bob = make_user("bob")
    rec = record(host_id, [player("Bob", 1, vote(0, 0), user_id=bob)], questions=[poll(0)])
    gid = save(flask_app, rec)
    assert report_of(flask_app, gid)["summary"]["accuracy"] is None
    with flask_app.app_context():
        user = db.session.get(User, bob)
        assert (user.xp, user.daily_streak) == (0, 0)
        assert profile_stats(user)["games"] == 0


# ---- quiz_stats --------------------------------------------------------------------------


@pytest.fixture
def mixed(client):
    """A saved quiz: one poll, then two quiz questions. Returns (quiz id, question ids)."""
    qs = [quiz_question("Best?", type="poll"), quiz_question("One?"), quiz_question("Two?")]
    data = create(client, quiz_body(questions=qs))
    return data["id"], [q["id"] for q in data["quiz"]["questions"]]


def play(flask_app, host_id, quiz_id, *players, **over):
    """Save a game of the quiz as it is now."""
    with flask_app.app_context():
        questions = db.session.get(Quiz, quiz_id).to_game_dict()["questions"]
    return save(flask_app, record(host_id, players, quiz_id=quiz_id, questions=questions, **over))


def stats_of(flask_app, quiz_id):
    with flask_app.app_context():
        return quiz_stats(db.session.get(Quiz, quiz_id))


def test_quiz_stats_before_any_game(flask_app, mixed):
    stats = stats_of(flask_app, mixed[0])
    assert (stats["games"], stats["players"], stats["accuracy"], stats["last_played"]) == (
        0,
        0,
        None,
        None,
    )
    assert stats["hardest"] == []
    assert [(q["answers"], q["correct_pct"], q["votes"]) for q in stats["questions"]] == [
        (0, None, [0, 0]),
        (0, None, None),
        (0, None, None),
    ]


def test_quiz_stats_adds_up_games_without_deleted_ones(flask_app, host_id, mixed):
    quiz_id, (_, one, two) = mixed
    play(
        flask_app, host_id, quiz_id,
        player("Ana", 1, vote(0, 1), answer(1, 0, 1000, 975), answer(2, 1, 3000)),
        player("Bob", 2, answer(2, 0, 1000, 975), first_q=2),
    )  # fmt: skip
    play(flask_app, host_id, quiz_id, player("Cy", 1, vote(0, 0), answer(1, 1, 3000)), played=2)
    gone = play(flask_app, host_id, quiz_id, player("Dee", 1, vote(0, 0), answer(1, 1, 9000)))
    with flask_app.app_context():
        db.session.get(GameSession, gone).host_deleted_at = utcnow()
        db.session.commit()
    stats = stats_of(flask_app, quiz_id)
    assert (stats["games"], stats["players"]) == (2, 3)
    assert stats["accuracy"] == 50  # Ana 1 of 2, Bob 1 of 1, Cy 0 of 1
    assert [(q["answers"], q["correct_pct"], q["avg_ms"]) for q in stats["questions"]] == [
        (2, None, 1000),
        (2, 50, 2000),
        (2, 50, 2000),
    ]
    assert stats["questions"][0]["votes"] == [1, 1]
    assert stats["hardest"] == [one, two]


def test_quiz_stats_after_the_poll_options_were_edited(flask_app, host_id, mixed, client):
    quiz_id, _ = mixed
    play(flask_app, host_id, quiz_id, player("Ana", 1, vote(0, 1)))
    with flask_app.app_context():
        body = db.session.get(Quiz, quiz_id).to_data()
    body["questions"][0]["options"] = ["New", "Newer", "Newest"]
    assert client.post(f"/quizzes/{quiz_id}", json=body).status_code == 200
    play(flask_app, host_id, quiz_id, player("Bob", 1, vote(0, 2)))
    assert stats_of(flask_app, quiz_id)["questions"][0]["votes"] == [0, 0, 1]


def test_quiz_stats_leaves_out_answers_from_before_a_type_switch(flask_app, host_id, mixed, client):
    quiz_id, (_, one, _) = mixed
    play(flask_app, host_id, quiz_id, player("Ana", 1, answer(1, 0, 1000, 975), answer(2, 1, 1000)))
    with flask_app.app_context():
        body = db.session.get(Quiz, quiz_id).to_data()
    body["questions"][1]["type"] = "poll"
    assert client.post(f"/quizzes/{quiz_id}", json=body).status_code == 200
    play(flask_app, host_id, quiz_id, player("Bob", 1, vote(1, 1)))
    stats = stats_of(flask_app, quiz_id)
    switched = stats["questions"][1]
    assert (switched["id"], switched["answers"], switched["votes"]) == (one, 1, [0, 1])
    assert stats["accuracy"] == 33  # Ana 1 of 2 as played then, Bob 0 of 1


def test_stats_page_is_for_the_owner_only(flask_app, host_id, mixed, client, make_user):
    quiz_id, _ = mixed
    url = f"/quizzes/{quiz_id}/stats"
    assert client.get(url).status_code == 200
    play(flask_app, host_id, quiz_id, player("Ana", 1, vote(0, 1), answer(1, 0, 1000, 975)))
    assert client.get(url).status_code == 200
    other = log_in(flask_app.test_client(), make_user("otto"))
    assert other.get(url).status_code == 404
    assert flask_app.test_client().get(url).status_code == 302


def test_a_new_question_never_inherits_a_deleted_ones_answers(flask_app, host_id, mixed, client):
    quiz_id, (_, _, last) = mixed
    play(flask_app, host_id, quiz_id, player("Ana", 1, answer(2, 1, 1000)))
    with flask_app.app_context():
        body = db.session.get(Quiz, quiz_id).to_data()
    dropped = body["questions"].pop()
    body = client.post(f"/quizzes/{quiz_id}", json=body).get_json()["quiz"]
    body["questions"].append({**dropped, "id": None, "text": "Brand new?"})
    saved = client.post(f"/quizzes/{quiz_id}", json=body).get_json()["quiz"]
    assert saved["questions"][-1]["id"] > last
    stats = stats_of(flask_app, quiz_id)
    assert (stats["questions"][-1]["answers"], stats["questions"][-1]["correct_pct"]) == (0, None)

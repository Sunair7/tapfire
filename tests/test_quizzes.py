"""Quiz library, editor JSON API, delete and hosting (docs/CONTRACT.md section 8)."""

import json
import re
from datetime import datetime, timedelta, timezone

import pytest
from conftest import flashes, log_in
from sqlalchemy import func, select

from app import db
from app.data.demo_quiz import DEMO_QUIZ
from app.i18n import t
from app.models import Question, Quiz, UTCDateTime, utcnow
from app.routes import quiz as quiz_routes
from app.services import game_state as gs
from app.services.quiz_rules import editor_config

LOGIN_REQUIRED = {"ok": False, "errors": [{"path": "", "code": "login_required"}]}


def question(text="Closest star?", **over):
    q = {
        "text": text,
        "options": ["Sun", "Sirius"],
        "correct": [0],
        "time_limit": 20,
        "points": 1000,
    }
    q.update(over)
    return q


def quiz_body(n=1, **over):
    data = {"title": "Space Trivia", "description": "", "category": "science"}
    data["questions"] = [question(f"Question {i}?") for i in range(n)]
    data.update(over)
    return data


@pytest.fixture
def ana(make_user):
    return make_user("ana")


@pytest.fixture
def client(flask_app, ana):
    return log_in(flask_app.test_client(), ana)


@pytest.fixture
def other(flask_app, make_user):
    """A second logged-in user with one quiz. Returns (client, quiz id)."""
    c = log_in(flask_app.test_client(), make_user("bob"))
    return c, create(c, quiz_body(title="Bob's quiz"))["id"]


def create(c, body):
    resp = c.post("/quizzes", json=body)
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()


def db_quiz(flask_app, quiz_id):
    """(quiz.to_data(), owner id, is_public, [positions]) from a fresh session, or None."""
    with flask_app.app_context():
        quiz = db.session.get(Quiz, quiz_id)
        if quiz is None:
            return None
        return quiz.to_data(), quiz.owner_id, quiz.is_public, [q.position for q in quiz.questions]


def count(flask_app, model):
    with flask_app.app_context():
        return db.session.scalar(select(func.count()).select_from(model))


# ---- login required ----------------------------------------------------------------


@pytest.mark.parametrize("path", ["/quizzes", "/quizzes/new", "/quizzes/1/edit"])
def test_pages_redirect_to_login(http, clean_db, path):
    resp = http.get(path)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login?next=" + path.replace("/", "%2F")


@pytest.mark.parametrize("path", ["/quizzes/1/delete", "/quizzes/1/host"])
def test_form_posts_redirect_to_login(http, clean_db, path):
    resp = http.post(path)
    assert resp.status_code == 302 and resp.headers["Location"].startswith("/login?next=")


@pytest.mark.parametrize("path", ["/quizzes", "/quizzes/1"])
def test_json_gets_401(http, clean_db, path):
    resp = http.post(path, json=quiz_body())
    assert resp.status_code == 401 and resp.get_json() == LOGIN_REQUIRED
    assert count(http.application, Quiz) == 0


# ---- create --------------------------------------------------------------------------


def test_create(flask_app, client, ana):
    body = quiz_body(
        title="  Space Trivia ",
        questions=[question(" Closest star? ", options=["Sun ", " Sirius"]), question("Two?")],
    )
    resp = client.post("/quizzes", json=body)
    assert resp.status_code == 201
    data = resp.get_json()
    assert set(data) == {"ok", "id", "edit_url", "quiz"}
    assert data["ok"] is True and isinstance(data["id"], int)
    assert data["edit_url"] == f"/quizzes/{data['id']}/edit"
    saved, owner, is_public, positions = db_quiz(flask_app, data["id"])
    assert data["quiz"] == saved
    assert (owner, is_public, positions) == (ana, False, [0, 1])
    assert saved["title"] == "Space Trivia"
    first = saved["questions"][0]
    assert (first["text"], first["options"]) == ("Closest star?", ["Sun", "Sirius"])
    assert all(isinstance(q["id"], int) for q in saved["questions"])


def test_create_ignores_ids_and_fields_it_does_not_own(flask_app, client, other, ana):
    _bob, bob_quiz = other
    before = db_quiz(flask_app, bob_quiz)
    body = quiz_body(id=bob_quiz, owner_id=999, is_public=True, created_at="2000-01-01")
    data = create(client, body)
    assert data["id"] != bob_quiz
    _saved, owner, is_public, _positions = db_quiz(flask_app, data["id"])
    assert (owner, is_public) == (ana, False)
    assert db_quiz(flask_app, bob_quiz) == before


def test_create_rejects_question_ids(flask_app, client, other):
    _bob, bob_quiz = other
    bob_qid = db_quiz(flask_app, bob_quiz)[0]["questions"][0]["id"]
    resp = client.post("/quizzes", json=quiz_body(questions=[question(id=bob_qid)]))
    assert resp.status_code == 400
    assert resp.get_json() == {
        "ok": False,
        "errors": [{"path": "questions.0.id", "code": "invalid"}],
    }
    assert count(flask_app, Quiz) == 1


def test_create_with_bad_data_saves_nothing(flask_app, client):
    resp = client.post("/quizzes", json=quiz_body(title="x", questions=[question(points=1)]))
    assert resp.status_code == 400
    assert resp.get_json() == {
        "ok": False,
        "errors": [
            {"path": "title", "code": "title_length"},
            {"path": "questions.0.points", "code": "points_invalid"},
        ],
    }
    assert count(flask_app, Quiz) == 0 and count(flask_app, Question) == 0


@pytest.mark.parametrize(
    "kwargs",
    [
        {"data": "{not json", "content_type": "application/json"},
        {"data": "", "content_type": "application/json"},
        {"json": [1, 2]},
        {"json": "quiz"},
        {"json": None},
        {"data": json.dumps(quiz_body()), "content_type": "text/plain"},
        {"data": {"title": "Space Trivia"}},  # a form post
    ],
)
def test_malformed_body_is_400(flask_app, client, kwargs):
    resp = client.post("/quizzes", **kwargs)
    assert resp.status_code == 400
    assert resp.get_json() == {"ok": False, "errors": [{"path": "", "code": "invalid"}]}
    assert count(flask_app, Quiz) == 0


def test_body_over_256_kb_is_rejected(flask_app, client):
    body = quiz_body(description="x" * (256 * 1024))
    assert client.post("/quizzes", json=body).status_code == 413
    assert count(flask_app, Quiz) == 0


# ---- update ----------------------------------------------------------------------------


def test_update_keeps_ids_reorders_adds_and_removes(flask_app, client):
    data = create(client, quiz_body(3))
    quiz_id = data["id"]
    q0, q1, q2 = data["quiz"]["questions"]
    before = updated_at(flask_app, quiz_id)
    body = {
        **data["quiz"],
        "title": "Renamed",
        "category": "history",
        "description": "Now with text",
        "questions": [
            {**q2, "text": "Third, now first?"},
            question("Brand new?", options=["a", "b", "c"], correct=[2]),
            q0,
        ],
    }
    resp = client.post(f"/quizzes/{quiz_id}", json=body)
    assert resp.status_code == 200
    out = resp.get_json()
    assert out["ok"] is True and out["id"] == quiz_id
    assert out["edit_url"] == f"/quizzes/{quiz_id}/edit"
    saved, _owner, _public, positions = db_quiz(flask_app, quiz_id)
    assert out["quiz"] == saved
    assert positions == [0, 1, 2]
    ids = [q["id"] for q in saved["questions"]]
    assert ids[0] == q2["id"] and ids[2] == q0["id"]
    assert ids[1] not in {q0["id"], q1["id"], q2["id"]}
    assert [q["text"] for q in saved["questions"]] == [
        "Third, now first?",
        "Brand new?",
        q0["text"],
    ]
    assert (saved["title"], saved["category"], saved["description"]) == (
        "Renamed",
        "history",
        "Now with text",
    )
    with flask_app.app_context():
        assert db.session.get(Question, q1["id"]) is None
    assert count(flask_app, Question) == 3
    assert updated_at(flask_app, quiz_id) > before


def updated_at(flask_app, quiz_id):
    with flask_app.app_context():
        return db.session.get(Quiz, quiz_id).updated_at


def test_editing_only_questions_bumps_updated_at(flask_app, client):
    data = create(client, quiz_body(1))
    before = updated_at(flask_app, data["id"])
    body = data["quiz"]
    body["questions"][0]["text"] = "Changed?"
    assert client.post(f"/quizzes/{data['id']}", json=body).status_code == 200
    assert updated_at(flask_app, data["id"]) > before


def test_update_with_bad_data_saves_nothing(flask_app, client):
    data = create(client, quiz_body(2))
    before = db_quiz(flask_app, data["id"])
    body = {**data["quiz"], "title": "OK title", "questions": [question("New?", correct=[5])]}
    resp = client.post(f"/quizzes/{data['id']}", json=body)
    assert resp.status_code == 400
    assert resp.get_json()["errors"] == [{"path": "questions.0.correct", "code": "correct_invalid"}]
    assert db_quiz(flask_app, data["id"]) == before


def test_update_cannot_take_another_quizs_question(flask_app, client, other):
    _bob, bob_quiz = other
    bob_before = db_quiz(flask_app, bob_quiz)
    bob_qid = bob_before[0]["questions"][0]["id"]
    data = create(client, quiz_body(1))
    body = {**data["quiz"], "questions": [question(id=bob_qid)]}
    resp = client.post(f"/quizzes/{data['id']}", json=body)
    assert resp.status_code == 400
    assert resp.get_json()["errors"] == [{"path": "questions.0.id", "code": "invalid"}]
    assert db_quiz(flask_app, bob_quiz) == bob_before


def test_update_ignores_body_id(flask_app, client):
    a = create(client, quiz_body(title="Quiz A"))
    b = create(client, quiz_body(title="Quiz B"))
    body = {**a["quiz"], "id": b["id"], "title": "A renamed"}
    resp = client.post(f"/quizzes/{a['id']}", json=body)
    assert resp.get_json()["id"] == a["id"]
    assert db_quiz(flask_app, b["id"])[0]["title"] == "Quiz B"


def test_save_round_trip_is_stable(flask_app, client):
    """Saving the returned QuizData unchanged keeps every id (the editor relies on it)."""
    data = create(client, quiz_body(3))
    again = client.post(f"/quizzes/{data['id']}", json=data["quiz"]).get_json()
    assert {**again["quiz"], "updated_at": None} == {**data["quiz"], "updated_at": None}


# ---- other users' quizzes ---------------------------------------------------------------


def test_another_users_quiz_is_404(flask_app, client, other):
    _bob, bob_quiz = other
    before = db_quiz(flask_app, bob_quiz)
    assert client.get(f"/quizzes/{bob_quiz}/edit").status_code == 404
    assert client.post(f"/quizzes/{bob_quiz}", json=quiz_body(title="Mine now")).status_code == 404
    assert client.post(f"/quizzes/{bob_quiz}/delete").status_code == 404
    assert client.post(f"/quizzes/{bob_quiz}/host").status_code == 404
    assert db_quiz(flask_app, bob_quiz) == before
    assert gs._games == {}


@pytest.mark.parametrize(
    "method, path",
    [
        ("get", "/quizzes/999/edit"),
        ("post", "/quizzes/999"),
        ("post", "/quizzes/999/delete"),
        ("post", "/quizzes/999/host"),
    ],
)
def test_missing_quiz_is_404(client, method, path):
    kwargs = {"json": quiz_body()} if path == "/quizzes/999" else {}
    assert getattr(client, method)(path, **kwargs).status_code == 404


# ---- delete -----------------------------------------------------------------------------


def test_delete_removes_quiz_and_questions(flask_app, client, other):
    data = create(client, quiz_body(3))
    resp = client.post(f"/quizzes/{data['id']}/delete")
    assert resp.status_code == 302 and resp.headers["Location"] == "/quizzes"
    assert flashes(client) == [("success", t("flash.quiz_deleted"))]
    assert db_quiz(flask_app, data["id"]) is None
    assert count(flask_app, Question) == 1  # only Bob's
    assert client.get(f"/quizzes/{data['id']}/edit").status_code == 404


def test_delete_needs_post(client):
    data = create(client, quiz_body())
    assert client.get(f"/quizzes/{data['id']}/delete").status_code == 405


# ---- pages -----------------------------------------------------------------------------------


def test_list_shows_own_quizzes_newest_first(client, other, rendered):
    first = create(client, quiz_body(title="First"))
    create(client, quiz_body(title="Second"))
    assert client.get("/quizzes").status_code == 200
    name, ctx = rendered[-1]
    assert name == "quiz/list.html"
    assert [q.title for q in ctx["quizzes"]] == ["Second", "First"]
    # Editing the older quiz moves it to the top.
    client.post(f"/quizzes/{first['id']}", json={**first["quiz"], "title": "First edited"})
    client.get("/quizzes")
    assert [q.title for q in rendered[-1][1]["quizzes"]] == ["First edited", "Second"]


def test_list_page_renders_counts_and_actions(client):
    data = create(client, quiz_body(2))
    html = client.get("/quizzes").get_data(as_text=True)
    assert t("dash.questions_other", count=2) in html
    for action in ("edit", "delete", "host"):
        assert f"/quizzes/{data['id']}/{action}" in html


def test_empty_list(client, rendered):
    assert client.get("/quizzes").status_code == 200
    assert rendered[-1][1]["quizzes"] == []


def test_new_page(client, rendered):
    assert client.get("/quizzes/new").status_code == 200
    name, ctx = rendered[-1]
    assert name == "quiz/edit.html"
    assert ctx["quiz"] is None and ctx["quiz_data"] is None
    assert ctx["editor_config"] == editor_config()


def test_edit_page(client, rendered):
    data = create(client, quiz_body(2))
    resp = client.get(data["edit_url"])
    assert resp.status_code == 200
    name, ctx = rendered[-1]
    assert name == "quiz/edit.html"
    assert ctx["quiz"].id == data["id"]
    assert ctx["quiz_data"] == data["quiz"]
    assert ctx["editor_config"] == editor_config()
    html = resp.get_data(as_text=True)
    embedded = re.search(r'<script id="quiz-data" type="application/json">(.*?)</script>', html)
    assert json.loads(embedded.group(1)) == data["quiz"]


XSS = "</script><script>alert(1)</script><img src=x onerror=alert(2)>\"'"


def test_user_text_is_escaped_on_every_page(client):
    body = quiz_body(title=XSS[:80], questions=[question(XSS[:200], options=["<b>a</b>", "b"])])
    data = create(client, body)
    pages = [
        client.get("/quizzes"),
        client.get(data["edit_url"]),
        client.get(client.post(f"/quizzes/{data['id']}/host").headers["Location"]),
    ]
    for resp in pages:
        assert resp.status_code == 200
        html = resp.get_data(as_text=True)
        assert "<script>alert(1)" not in html and "<img src=x" not in html
        assert "<b>a</b>" not in html


# ---- game dict and hosting ----------------------------------------------------------------


def test_to_game_dict_has_demo_quiz_shape(flask_app, client):
    data = create(client, quiz_body(2))
    with flask_app.app_context():
        game = db.session.get(Quiz, data["id"]).to_game_dict()
    assert set(game) == set(DEMO_QUIZ)
    for q, demo_q in zip(game["questions"], DEMO_QUIZ["questions"], strict=False):
        # Saved quizzes also carry the question's row id, for game history (section 9).
        assert set(q) == set(demo_q) | {"id", "type"}
        same = {k: v for k, v in q.items() if k not in ("id", "type")}
        assert {k: type(v) for k, v in same.items()} == {k: type(v) for k, v in demo_q.items()}
    assert game == {
        "title": "Space Trivia",
        "category": data["quiz"]["category"],
        "questions": data["quiz"]["questions"],
    }


def test_host_own_quiz_starts_a_live_game(flask_app, client):
    data = create(client, quiz_body(3))
    resp = client.post(f"/quizzes/{data['id']}/host")
    assert resp.status_code == 302
    code = re.fullmatch(r"/host/(\d{6})", resp.headers["Location"]).group(1)
    game = gs.get_game(code)
    with flask_app.app_context():
        assert game.quiz == db.session.get(Quiz, data["id"]).to_game_dict()
    assert len(game.questions) == 3
    with client.session_transaction() as session:
        assert session["host_tokens"][-1] == [code, game.host_token]
    page = client.get(f"/host/{code}")
    assert page.status_code == 200 and "Space Trivia" in page.get_data(as_text=True)


def test_editing_or_deleting_does_not_change_a_running_game(flask_app, client):
    data = create(client, quiz_body(2))
    code = client.post(f"/quizzes/{data['id']}/host").headers["Location"].rsplit("/", 1)[1]
    game = gs.get_game(code)
    snapshot = json.loads(json.dumps(game.quiz))
    edited = data["quiz"]
    edited["title"] = "Changed"
    edited["questions"][0]["options"][0] = "Changed"
    edited["questions"].pop()
    assert client.post(f"/quizzes/{data['id']}", json=edited).status_code == 200
    assert game.quiz == snapshot
    client.post(f"/quizzes/{data['id']}/delete")
    assert gs.get_game(code).quiz == snapshot


def test_host_needs_post(client):
    data = create(client, quiz_body())
    assert client.get(f"/quizzes/{data['id']}/host").status_code == 405


@pytest.mark.parametrize("path", ["/quizzes/1/delete", "/quizzes/1/host"])
def test_post_only_urls_are_not_reused_as_next(http, clean_db, path):
    # After logging in, the browser would GET `next`, and these URLs only accept POST.
    resp = http.post(path)
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/login?next=%2Fquizzes"


def test_new_quiz_created_and_updated_times_match(flask_app, make_user):
    owner = make_user("ana")
    with flask_app.app_context():
        quiz = Quiz(owner_id=owner)
        quiz.apply(
            {
                "title": "Same time",
                "description": "",
                "category": "general",
                "questions": [
                    {
                        "id": None,
                        "text": "Q?",
                        "options": ["a", "b"],
                        "correct": [0],
                        "time_limit": 20,
                        "points": 1000,
                    }
                ],
            }
        )
        db.session.add(quiz)
        db.session.commit()
        assert quiz.created_at == quiz.updated_at


def test_a_stale_tab_cannot_overwrite_a_newer_save(flask_app, client):
    first = create(client, quiz_body())["quiz"]  # both tabs load this version
    url = f"/quizzes/{first['id']}"
    newer = client.post(url, json={**first, "title": "Tab one"}).get_json()["quiz"]
    resp = client.post(url, json={**first, "title": "Tab two"})
    assert resp.status_code == 409
    assert resp.get_json() == {"ok": False, "errors": [{"path": "", "code": "conflict"}]}
    assert db_quiz(flask_app, first["id"])[0] == newer
    assert client.post(url, json={**newer, "title": "Tab one again"}).status_code == 200


def test_of_two_saves_at_the_same_moment_only_one_wins(flask_app, client, monkeypatch):
    quiz = create(client, quiz_body())["quiz"]
    real = quiz_routes.validate_quiz

    def other_tab_saves_first(*args, **kwargs):
        sql = db.update(Quiz).values(updated_at=utcnow())
        db.session.execute(sql, execution_options={"synchronize_session": False})
        return real(*args, **kwargs)

    monkeypatch.setattr(quiz_routes, "validate_quiz", other_tab_saves_first)
    resp = client.post(f"/quizzes/{quiz['id']}", json={**quiz, "title": "Too late"})
    assert (resp.status_code, resp.get_json()["errors"][0]["code"]) == (409, "conflict")
    assert db_quiz(flask_app, quiz["id"])[0]["title"] == quiz["title"]


def test_times_from_a_database_in_another_zone_read_back_as_utc():
    local = datetime(2026, 12, 22, 17, 0, tzinfo=timezone(timedelta(hours=5)))
    value = UTCDateTime().process_result_value(local, None)
    assert value.isoformat() == "2026-12-22T12:00:00+00:00"

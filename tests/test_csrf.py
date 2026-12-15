"""CSRF on forms and JSON saves, in a separate app with WTF_CSRF_ENABLED on."""

import re

import pytest
from conftest import FAST_HASH, log_in
from werkzeug.security import generate_password_hash

from app import create_app, db, socketio
from app.models import Quiz, User

BODY = {
    "title": "Space Trivia",
    "description": "",
    "category": "science",
    "questions": [
        {"text": "Q?", "options": ["a", "b"], "correct": [0], "time_limit": 20, "points": 1000}
    ],
}


@pytest.fixture(scope="module")
def csrf_app():
    # Skip socketio.init_app: SocketIO is a singleton, and re-initialising it would swap the
    # server used by the session-wide app in the socket tests.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(socketio, "init_app", lambda *a, **k: None)
        app = create_app("testing")
    app.config["WTF_CSRF_ENABLED"] = True
    with app.app_context():
        user = User(username="ana", email="ana@example.com")
        user.password_hash = generate_password_hash("correct horse", method=FAST_HASH)
        db.session.add(user)
        db.session.commit()
        app.config["TEST_USER_ID"] = user.id
    return app


def token_from(client, path):
    html = client.get(path).get_data(as_text=True)
    return re.search(r'<meta name="csrf-token" content="([^"]+)"', html).group(1)


def quiz_count(app):
    with app.app_context():
        return db.session.query(Quiz).count()


@pytest.fixture
def client(csrf_app):
    return log_in(csrf_app.test_client(), csrf_app.config["TEST_USER_ID"])


def test_json_save_without_token_is_rejected(csrf_app, client):
    before = quiz_count(csrf_app)
    resp = client.post("/quizzes", json=BODY)
    assert resp.status_code == 400
    assert quiz_count(csrf_app) == before


def test_json_save_with_wrong_token_is_rejected(csrf_app, client):
    token_from(client, "/quizzes/new")  # the session has a real token
    resp = client.post("/quizzes", json=BODY, headers={"X-CSRFToken": "forged"})
    assert resp.status_code == 400


def test_json_save_with_token_works(csrf_app, client):
    token = token_from(client, "/quizzes/new")
    resp = client.post("/quizzes", json=BODY, headers={"X-CSRFToken": token})
    assert resp.status_code == 201
    data = resp.get_json()
    resp = client.post(f"/quizzes/{data['id']}", json=data["quiz"], headers={"X-CSRFToken": token})
    assert resp.status_code == 200


def test_login_form_without_token_is_rejected(csrf_app):
    client = csrf_app.test_client()
    client.get("/login")
    form = {"login": "ana", "password": "correct horse"}
    assert client.post("/login", data=form).status_code == 400
    assert client.get("/quizzes").status_code == 302  # still logged out
    token = token_from(client, "/login")
    assert client.post("/login", data={**form, "csrf_token": token}).status_code == 302
    assert client.get("/quizzes").status_code == 200


@pytest.mark.parametrize("path", ["/logout", "/signup"])
def test_other_forms_without_token_are_rejected(csrf_app, client, path):
    assert client.post(path, data={}).status_code == 400


def test_delete_and_host_without_token_are_rejected(csrf_app, client):
    token = token_from(client, "/quizzes/new")
    quiz_id = client.post("/quizzes", json=BODY, headers={"X-CSRFToken": token}).get_json()["id"]
    assert client.post(f"/quizzes/{quiz_id}/delete").status_code == 400
    assert client.post(f"/quizzes/{quiz_id}/host").status_code == 400
    assert client.get(f"/quizzes/{quiz_id}/edit").status_code == 200  # still there


def test_stale_token_gets_json_with_a_fresh_token(csrf_app, client):
    # Logged in again in another tab: the editor's token is stale, the session is valid.
    resp = client.post("/quizzes", json=BODY, headers={"X-CSRFToken": "stale"})
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["errors"] == [{"path": "", "code": "csrf"}]
    retry = client.post("/quizzes", json=BODY, headers={"X-CSRFToken": body["csrf_token"]})
    assert retry.status_code == 201


def test_lost_session_json_save_gets_401_not_an_html_page(csrf_app):
    client = csrf_app.test_client()  # no session cookie at all
    resp = client.post("/quizzes", json=BODY, headers={"X-CSRFToken": "whatever"})
    assert resp.status_code == 401
    assert resp.get_json()["errors"] == [{"path": "", "code": "login_required"}]


def test_form_csrf_error_is_still_an_html_page(csrf_app, client):
    resp = client.post("/logout")
    assert resp.status_code == 400
    assert resp.mimetype == "text/html"

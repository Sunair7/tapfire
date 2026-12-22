"""Per-IP limits on POST /login, /signup and /quizzes/<id>/host, in a separate app."""

import pytest
from conftest import FAST_HASH, log_in
from werkzeug.security import generate_password_hash

import config
from app import create_app, db, limiter, socketio
from app.models import User

QUIZ = {
    "title": "Space Trivia",
    "description": "",
    "category": "science",
    "questions": [
        {"text": "Q?", "options": ["a", "b"], "correct": [0], "time_limit": 20, "points": 1000}
    ],
}


@pytest.fixture
def limited_app():
    # The limiter is a module-global: enable it only for this app and switch it back off after,
    # so the session-wide app stays unlimited. SocketIO is skipped for the same reason.
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(limiter, "enabled", False)
        mp.setattr(config.TestingConfig, "RATELIMIT_ENABLED", True)
        mp.setattr(socketio, "init_app", lambda *a, **k: None)
        app = create_app("testing")
        assert limiter.enabled
        limiter.reset()  # counts from an earlier test
        yield app


@pytest.mark.parametrize("path", ["/login", "/signup"])
def test_auth_posts_are_limited_to_30_per_minute(limited_app, path):
    client = limited_app.test_client()
    for i in range(30):
        assert client.post(path, data={"login": f"user{i}"}).status_code == 200
    resp = client.post(path, data={"login": "one more"})
    assert resp.status_code == 429
    assert client.get(path).status_code == 200  # GET is not limited


def test_password_guesses_are_limited_per_account(limited_app):
    client = limited_app.test_client()
    for name in ["ana", "ANA", " ana "] * 3 + ["ana"]:
        assert client.post("/login", data={"login": name, "password": "x"}).status_code == 200
    assert client.post("/login", data={"login": "ana", "password": "x"}).status_code == 429
    assert client.post("/login", data={"login": "bob", "password": "x"}).status_code == 200


def test_hosting_a_quiz_is_limited_to_10_per_minute(limited_app):
    with limited_app.app_context():
        user = User(username="ana", email="ana@example.com")
        user.password_hash = generate_password_hash("x" * 8, method=FAST_HASH)
        db.session.add(user)
        db.session.commit()
        client = log_in(limited_app.test_client(), user.id)
    quiz_id = client.post("/quizzes", json=QUIZ).get_json()["id"]
    for _ in range(10):
        assert client.post(f"/quizzes/{quiz_id}/host").status_code == 302
    assert client.post(f"/quizzes/{quiz_id}/host").status_code == 429

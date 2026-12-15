"""Shared fixtures.

Game state and the socket rate limiter are module-global, so they are reset
around every test. The Flask app is built once per session: SocketIO is a
module-global singleton, so every create_app() call replaces its server.
"""

import pytest
from flask import template_rendered
from werkzeug.security import generate_password_hash

from app.services import game_state as gs
from app.services import rate_limit as rl

# A cheap hash for users the tests make directly; sign-up itself uses scrypt.
FAST_HASH = "pbkdf2:sha256:1"


@pytest.fixture(autouse=True)
def _clean_state():
    gs.reset()
    rl._limiter = None
    yield
    gs.reset()
    rl._limiter = None


@pytest.fixture(scope="session")
def flask_app():
    from app import create_app

    return create_app("testing")


@pytest.fixture
def http(flask_app):
    return flask_app.test_client()


@pytest.fixture
def clean_db(flask_app):
    """Empty tables. The session app shares one in-memory database across tests."""
    from app import db

    with flask_app.app_context():
        db.drop_all()
        db.create_all()


@pytest.fixture
def rendered(flask_app):
    """(template name, context) of every template rendered during the test."""
    seen = []

    def record(_sender, template, context, **_extra):
        seen.append((template.name, context))

    template_rendered.connect(record, flask_app)
    yield seen
    template_rendered.disconnect(record, flask_app)


@pytest.fixture
def make_user(flask_app, clean_db):
    """make_user("ana") -> id. Email is <name>@example.com, password "password-<name>"."""
    from app import db
    from app.models import User

    def make(username, email=None, password=None):
        with flask_app.app_context():
            user = User(
                username=username,
                email=email or f"{username.lower()}@example.com",
                password_hash=generate_password_hash(
                    password or f"password-{username}", method=FAST_HASH
                ),
            )
            db.session.add(user)
            db.session.commit()
            return user.id

    return make


def log_in(client, user_id):
    """Log a test client in without a password round trip."""
    with client.session_transaction() as session:
        session["_user_id"] = str(user_id)
        session["_fresh"] = True
    return client


def flashes(client):
    with client.session_transaction() as session:
        return list(session.get("_flashes", []))

"""Shared fixtures.

Game state and the socket rate limiter are module-global, so they are reset
around every test. The Flask app is built once per session: SocketIO is a
module-global singleton, so every create_app() call replaces its server.
"""

import pytest

from app.services import game_state as gs
from app.services import rate_limit as rl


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

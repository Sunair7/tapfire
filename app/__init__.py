"""Application factory: wires extensions, pages, Socket.IO handlers and error pages."""

import os

from flask import Flask, render_template
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_socketio import SocketIO
from flask_wtf.csrf import CSRFError, CSRFProtect

from config import CONFIGS, DEV_SECRET

socketio = SocketIO()
csrf = CSRFProtect()
limiter = Limiter(get_remote_address)

# Registered at import, before init_app, so every app created later gets the handlers.
from . import sockets  # noqa: E402, F401

ERROR_KEYS = {
    400: "error.server_page",
    403: "error.forbidden_page",
    404: "error.not_found_page",
    429: "error.rate_limited_page",
    500: "error.server_page",
}


def create_app(env=None):
    env = env or os.environ.get("APP_ENV", "development")
    app = Flask(__name__)
    app.config.from_object(CONFIGS[env])
    if env == "production" and app.config["SECRET_KEY"] == DEV_SECRET:
        raise RuntimeError("Set SECRET_KEY before running in production.")

    csrf.init_app(app)
    limiter.init_app(app)
    # Threading mode: pure Python, no monkey-patching. One process only (see README).
    socketio.init_app(app, async_mode="threading")

    from .i18n import STRINGS, t

    app.jinja_env.globals.update(t=t, i18n_strings=STRINGS)

    from .routes.game import bp as game_bp

    app.register_blueprint(game_bp)

    _register_error_pages(app)
    return app


def _register_error_pages(app):
    def render(status):
        return render_template("error.html", status=status, message_key=ERROR_KEYS[status]), status

    for status in ERROR_KEYS:
        app.register_error_handler(status, lambda _e, s=status: render(s))
    app.register_error_handler(CSRFError, lambda _e: render(400))

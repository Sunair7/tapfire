"""Application factory: wires extensions, database, pages, Socket.IO handlers and error pages."""

import os
from functools import partial

from engineio.async_drivers._websocket_wsgi import SimpleWebSocketWSGI
from flask import Flask, flash, jsonify, redirect, render_template, request, url_for
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager, current_user, login_url
from flask_migrate import Migrate
from flask_socketio import SocketIO
from flask_sqlalchemy import SQLAlchemy
from flask_talisman import Talisman
from flask_wtf.csrf import CSRFError, CSRFProtect, generate_csrf
from sqlalchemy import MetaData
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.routing import IntegerConverter

from config import CONFIGS

socketio = SocketIO()
csrf = CSRFProtect()
limiter = Limiter(get_remote_address)
# Named constraints, so later SQLite batch migrations can drop or alter them.
db = SQLAlchemy(
    metadata=MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
)
migrate = Migrate()
login_manager = LoginManager()

# Registered at import, before init_app, so every app created later gets the handlers.
from . import sockets  # noqa: E402, F401

# No inline scripts or styles anywhere. The CDN entries name one package each: allowing all of
# jsDelivr would let an injected tag load any npm package.
CSP = {
    "default-src": "'self'",
    "script-src": [
        "'self'",
        "https://cdn.jsdelivr.net/npm/socket.io-client@4.8.4/",
        "https://cdn.jsdelivr.net/npm/canvas-confetti@1.9.4/",
    ],
    "worker-src": "blob:",  # canvas-confetti draws in a worker it builds itself
    "style-src": ["'self'", "https://fonts.googleapis.com"],
    "font-src": "https://fonts.gstatic.com",
    "img-src": ["'self'", "data:"],
    "object-src": "'none'",
    "base-uri": "'none'",
    "form-action": "'self'",
    "frame-ancestors": "'self'",
}

MAX_SOCKET_MESSAGE = 16 * 1024  # bytes; the largest real event is far below 1 KB


class IdConverter(IntegerConverter):
    """<int:id> in URLs. Longer numbers don't fit a database integer: 404, not a crash."""

    regex = r"\d{1,9}"


ERROR_KEYS = {
    400: "error.server_page",
    403: "error.forbidden_page",
    404: "error.not_found_page",
    413: "error.server_page",
    429: "error.rate_limited_page",
    500: "error.server_page",
}


def create_app(env=None):
    env = env or os.environ.get("APP_ENV", "development")
    app = Flask(__name__)
    app.config.from_object(CONFIGS[env])
    if env == "production":
        if len(app.config["SECRET_KEY"]) < 32:
            # Also refuses the placeholders in config.py and .env.example.
            raise RuntimeError("Set SECRET_KEY to 32 or more random characters in production.")
        if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
            # Most hosts wipe local files on every restart, and every account with them.
            raise RuntimeError("Set DATABASE_URL to a PostgreSQL database in production.")
    app.url_map.converters["int"] = IdConverter

    secure = app.config["SESSION_COOKIE_SECURE"]  # production: HTTPS only
    Talisman(
        app,
        force_https=secure,
        session_cookie_secure=secure,
        strict_transport_security=secure,
        strict_transport_security_include_subdomains=False,  # not ours to decide
        content_security_policy=CSP,
        permissions_policy=dict.fromkeys(("camera", "geolocation", "microphone"), "()"),
    )
    csrf.init_app(app)
    limiter.init_app(app)
    # Threading mode: pure Python, no monkey-patching. One process only (see README).
    socketio.init_app(app, async_mode="threading", max_http_buffer_size=MAX_SOCKET_MESSAGE)
    if socketio.server:
        # Engine.IO checks that size only once a whole WebSocket message is in memory, and a
        # small compressed message can unpack to a gigabyte. This limit works while receiving.
        socketio.server.eio._async["websocket"] = partial(
            SimpleWebSocketWSGI, max_message_size=MAX_SOCKET_MESSAGE
        )
    if app.config["PROXY_COUNT"]:
        # Outermost, around Socket.IO too, so its events also see the visitor's real address.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=app.config["PROXY_COUNT"], x_proto=1)

    from . import models  # noqa: F401  (registers the tables and the user_loader)

    db.init_app(app)
    # render_as_batch: SQLite can only ALTER a table by copying it.
    migrate.init_app(app, db, render_as_batch=True)

    from .i18n import STRINGS, t
    from .services.progression import BADGES

    login_manager.init_app(app)
    login_manager.unauthorized_handler(_unauthorized)

    app.jinja_env.globals.update(t=t, i18n_strings=STRINGS, badge_codes=BADGES)

    from .auth import bp as auth_bp
    from .routes.game import bp as game_bp
    from .routes.history import bp as history_bp
    from .routes.profile import bp as profile_bp
    from .routes.quiz import bp as quiz_bp

    app.register_blueprint(game_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(quiz_bp)
    app.register_blueprint(history_bp)
    app.register_blueprint(profile_bp)

    if app.testing:
        with app.app_context():
            db.drop_all()  # TEST_DATABASE_URL may still hold rows from the last run
            db.create_all()

    _register_error_pages(app)
    return app


def _register_error_pages(app):
    def render(status):
        return render_template("error.html", status=status, message_key=ERROR_KEYS[status]), status

    for status in ERROR_KEYS:
        app.register_error_handler(status, lambda _e, s=status: render(s))
    app.register_error_handler(CSRFError, _csrf_error(render))


def _login_required_json():
    return jsonify(ok=False, errors=[{"path": "", "code": "login_required"}]), 401


def _unauthorized():
    # The editor's fetch() must not follow a redirect to the login page.
    if request.is_json:
        return _login_required_json()
    from .i18n import t

    flash(t("flash.login_required"), "info")
    # A POST-only URL (delete, host) would 405 when reopened after login: go to the list.
    if request.method == "GET":
        target = request.full_path if request.query_string else request.path
    else:
        target = url_for("quiz.list")
    return redirect(login_url("auth.login", next_url=target))


def _csrf_error(render):
    def handler(_e):
        if not request.is_json:
            return render(400)
        if not current_user.is_authenticated:
            return _login_required_json()
        # Logged in again in another tab: the page's token is stale. Send a fresh one so the
        # editor can retry once without a reload (which would lose unsaved edits).
        errors = [{"path": "", "code": "csrf"}]
        return jsonify(ok=False, errors=errors, csrf_token=generate_csrf()), 400

    return handler

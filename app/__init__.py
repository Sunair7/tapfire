"""Application factory: wires extensions, database, pages, Socket.IO handlers and error pages."""

import os

from flask import Flask, render_template
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_login import LoginManager
from flask_migrate import Migrate
from flask_socketio import SocketIO
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFError, CSRFProtect
from sqlalchemy import MetaData

from config import CONFIGS, DEV_SECRET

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

    from . import models  # noqa: F401  (registers the tables and the user_loader)

    db.init_app(app)
    # render_as_batch: SQLite can only ALTER a table by copying it.
    migrate.init_app(app, db, render_as_batch=True)

    from .i18n import STRINGS, t

    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = t("flash.login_required")
    login_manager.login_message_category = "info"

    app.jinja_env.globals.update(t=t, i18n_strings=STRINGS)

    from .auth import bp as auth_bp
    from .routes.game import bp as game_bp
    from .routes.quiz import bp as quiz_bp

    app.register_blueprint(game_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(quiz_bp)

    if app.testing:
        with app.app_context():
            db.create_all()

    _register_error_pages(app)
    return app


def _register_error_pages(app):
    def render(status):
        return render_template("error.html", status=status, message_key=ERROR_KEYS[status]), status

    for status in ERROR_KEYS:
        app.register_error_handler(status, lambda _e, s=status: render(s))
    app.register_error_handler(CSRFError, lambda _e: render(400))

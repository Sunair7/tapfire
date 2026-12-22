"""Pages: home, create a game, host screen, player screen."""

import copy
import re
import socket
import time

import segno
from flask import (
    Blueprint,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required
from markupsafe import Markup

from .. import db, limiter
from ..data.demo_quiz import DEMO_QUIZ
from ..models import Quiz
from ..services import game_state as gs

bp = Blueprint("game", __name__)

MAX_HOSTED = 5  # host tokens kept in the session cookie
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")
CODE_RE = re.compile(r"[0-9]{6}")


def lan_ip():
    """This machine's Wi-Fi/LAN address, so phones can reach the dev server. Sends no packet."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
        except OSError:
            return "127.0.0.1"


def base_url():
    """Public base URL for join links: PUBLIC_URL, else this request's host with localhost
    swapped for the LAN IP (a phone cannot reach the laptop's localhost)."""
    if current_app.config["PUBLIC_URL"]:
        return current_app.config["PUBLIC_URL"]
    if request.host.startswith(LOCAL_HOSTS):
        return f"{request.scheme}://{lan_ip()}:{request.environ['SERVER_PORT']}"
    return request.host_url.rstrip("/")


@bp.get("/healthz")
def healthz():
    """Health check for the host. Shows callers their own address, to verify PROXY_COUNT.
    No database query: it would keep a serverless database awake all day."""
    return {"ok": True, "ip": request.remote_addr}


@bp.get("/")
def home():
    return render_template("home.html")


@bp.post("/host")
@limiter.limit("10 per minute")
def host_create():
    return _start_game(DEMO_QUIZ)


@bp.post("/quizzes/<int:quiz_id>/host")
@login_required
@limiter.limit("10 per minute")
def host_quiz(quiz_id):
    quiz = db.session.get(Quiz, quiz_id)
    if quiz is None or quiz.owner_id != current_user.id:
        abort(404)
    # A deep copy: the live game must not change if the quiz is edited mid-game.
    return _start_game(copy.deepcopy(quiz.to_game_dict()), quiz_id=quiz.id)


def _start_game(quiz, quiz_id=None):
    # Logged-in hosts get their games saved to history (docs/CONTRACT.md section 9).
    host_user_id = current_user.id if current_user.is_authenticated else None
    game = gs.create_game(
        quiz, current_app.config["MAX_PLAYERS"], time.monotonic(), host_user_id, quiz_id
    )
    # A list of [code, token] pairs: session JSON sorts dict keys, so a dict loses the order.
    hosted = session.get("host_tokens")
    hosted = hosted[-(MAX_HOSTED - 1) :] if isinstance(hosted, list) else []
    session["host_tokens"] = [*hosted, [game.code, game.host_token]]
    return redirect(url_for("game.host_screen", code=game.code))


@bp.get("/host/<code>")
def host_screen(code):
    game = gs.get_game(code)
    if game is None:
        abort(404)
    if not gs.is_host(game, session.get("host_tokens")):
        abort(403)
    join_url = f"{base_url()}/play?code={code}"
    qr = segno.make(join_url, error="m")
    return render_template(
        "host/game.html",
        code=code,
        join_url=join_url,
        join_url_display=join_url.split("://", 1)[1].split("?", 1)[0],
        # segno output is generated from our own URL, so it is safe markup.
        # omitsize: a viewBox instead of a fixed size, or CSS would crop the code, not scale it.
        qr_svg=Markup(
            qr.svg_inline(scale=8, border=2, dark="#0D0E17", light="#FFFFFF", omitsize=True)
        ),
        quiz_title=game.quiz["title"],
        total_questions=len(game.questions),
        max_players=game.max_players,
    )


@bp.get("/play")
def play():
    code = request.args.get("code", "")
    return render_template("player/play.html", prefill_code=code if CODE_RE.fullmatch(code) else "")

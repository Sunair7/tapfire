"""Accounts: sign up, log in, log out."""

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_limiter.util import get_remote_address
from flask_login import login_user, logout_user
from sqlalchemy.exc import IntegrityError

from . import db, limiter
from .forms import LoginForm, SignupForm
from .i18n import t
from .models import User
from .routes.profile import claim_and_flash
from .services.history import pending_claim_xp

bp = Blueprint("auth", __name__)


def safe_next(target):
    """`target` if it is a relative path on this site, else None. Browsers read `\\` as `/`
    and drop tabs and newlines, so those could turn "/\\evil.com" into "//evil.com"."""
    if (
        isinstance(target, str)
        and target.startswith("/")
        and not target.startswith("//")
        and "\\" not in target
        and target.isprintable()
    ):
        return target
    return None


def claim_pending():
    """After signing up or logging in: claim the game XP kept by POST /claim, if any."""
    token = session.pop("claim", None)
    if token is not None:
        claim_and_flash(token)


def render_auth(template, form):
    return render_template(template, form=form, claim_xp=pending_claim_xp(session.get("claim")))


@bp.route("/signup", methods=["GET", "POST"])
@limiter.limit("30 per minute", methods=["POST"])  # a whole classroom can share one IP
def signup():
    form = SignupForm()
    if form.validate_on_submit():
        user = User(username=form.username.data, email=form.email.data)
        user.set_password(form.password.data)
        db.session.add(user)
        try:
            db.session.commit()
        except IntegrityError:
            # Another sign-up took the name or email after we checked; re-checking says which.
            db.session.rollback()
            form.validate()
        else:
            login_user(user)
            flash(t("flash.signed_up", username=user.username), "success")
            claim_pending()
            return redirect(url_for("quiz.list"))
    return render_auth("auth/signup.html", form)


def _login_key():
    """Password guesses count per IP and account, so classmates don't use up each other's."""
    return f"{get_remote_address()} {request.form.get('login', '').strip().lower()[:254]}"


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("30 per minute", methods=["POST"])
@limiter.limit("10 per minute", methods=["POST"], key_func=_login_key)
def login():
    form = LoginForm()
    if form.validate_on_submit():
        login_user(form.user, remember=form.remember.data)
        flash(t("flash.logged_in", username=form.user.username), "success")
        claim_pending()
        # `next` comes from the query string (?next=) or a hidden form field.
        return redirect(safe_next(request.values.get("next")) or url_for("quiz.list"))
    return render_auth("auth/login.html", form)


@bp.post("/logout")
def logout():
    logout_user()
    session.pop("host_tokens", None)
    session.pop("claim", None)  # a shared device: the next person must not get these XP
    flash(t("flash.logged_out"), "info")
    return redirect(url_for("game.home"))

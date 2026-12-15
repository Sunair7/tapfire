"""Accounts: sign up, log in, log out."""

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import login_user, logout_user
from sqlalchemy.exc import IntegrityError

from . import db, limiter
from .forms import LoginForm, SignupForm
from .i18n import t
from .models import User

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


@bp.route("/signup", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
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
            return redirect(url_for("quiz.list"))
    return render_template("auth/signup.html", form=form)


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    form = LoginForm()
    if form.validate_on_submit():
        login_user(form.user, remember=form.remember.data)
        flash(t("flash.logged_in", username=form.user.username), "success")
        # `next` comes from the query string (?next=) or a hidden form field.
        return redirect(safe_next(request.values.get("next")) or url_for("quiz.list"))
    return render_template("auth/login.html", form=form)


@bp.post("/logout")
def logout():
    logout_user()
    session.pop("host_tokens", None)
    flash(t("flash.logged_out"), "info")
    return redirect(url_for("game.home"))

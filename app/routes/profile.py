"""Public profiles, the monthly leaderboard and claiming an anonymous game's XP
(docs/CONTRACT.md section 10)."""

from datetime import date

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for
from flask_login import current_user
from sqlalchemy import func, select

from .. import db, limiter, login_manager
from ..i18n import t
from ..models import Badge, User, UserBadge, utcnow
from ..services.history import (
    claim,
    monthly_leaderboard,
    monthly_rank,
    pending_claim_xp,
    profile_stats,
)
from ..services.progression import BADGES, current_streak, level_info

bp = Blueprint("profile", __name__)


@bp.get("/u/<username>")
def show(username):
    if "\0" in username:  # PostgreSQL refuses to search for it
        abort(404)
    # Usernames are ASCII, so Python's lower() matches the database's (and its index).
    user = db.first_or_404(select(User).where(func.lower(User.username) == username.lower()))
    earned = dict(
        db.session.execute(
            select(Badge.code, UserBadge.awarded_at)
            .join(UserBadge.badge)
            .where(UserBadge.user_id == user.id)
        ).all()
    )
    return render_template(
        "profile/show.html",
        user=user,
        level=level_info(user.xp),
        streak=current_streak(user.daily_streak, user.last_played_on, utcnow().date()),
        stats=profile_stats(user),
        badges=[{"code": code, "earned_at": earned.get(code)} for code in BADGES],
        is_me=current_user.is_authenticated and current_user.id == user.id,
    )


@bp.get("/profile")
def me():
    if not current_user.is_authenticated:
        return login_manager.unauthorized()
    return redirect(url_for("profile.show", username=current_user.username))


@bp.get("/leaderboard")
def leaderboard():
    now = utcnow()
    rows = monthly_leaderboard(now.year, now.month)
    me = None
    if current_user.is_authenticated and all(r["user_id"] != current_user.id for r in rows):
        me = monthly_rank(current_user, now.year, now.month)
    return render_template(
        "profile/leaderboard.html", rows=rows, month=date(now.year, now.month, 1), me=me
    )


def claim_and_flash(token):
    """Claim a game's XP for the logged-in user and flash the result."""
    progress = claim(current_user, token)
    if progress is None:
        flash(t("flash.claim_failed"), "error")
    else:
        flash(t("flash.claimed", xp=progress["xp_earned"]), "success")


@bp.post("/claim", endpoint="claim")
# Tokens are 192-bit secrets, so this only caps load. A room behind one IP claims together.
@limiter.limit("120 per minute")
def claim_xp():
    # "#claimed" tells the browser that this server has the token now (static/js/common.js).
    token = request.form.get("token")
    if current_user.is_authenticated:
        claim_and_flash(token)
        return redirect(url_for("profile.me", _anchor="claimed"))
    if pending_claim_xp(token) is None:
        flash(t("flash.claim_failed"), "error")
    else:
        session["claim"] = token  # claimed after signup or login (app/auth.py)
    return redirect(url_for("auth.signup", _anchor="claimed"))

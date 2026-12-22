"""Saved game reports: only the host who ran a game sees it. Other hosts' games are 404."""

import csv
import io
from datetime import UTC

from flask import Blueprint, Response, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from .. import db, login_manager
from ..i18n import t
from ..models import GameSession, Participant, utcnow
from ..services.history import build_report, csv_rows

bp = Blueprint("history", __name__)
PER_PAGE = 20


@bp.before_request
def _require_login():
    if not current_user.is_authenticated:
        return login_manager.unauthorized()


def own_game(id):
    """The current user's game with participants and answers loaded (no query per player)."""
    return db.first_or_404(
        select(GameSession)
        .filter_by(id=id, host_id=current_user.id, host_deleted_at=None)
        .options(selectinload(GameSession.participants).selectinload(Participant.answers))
    )


@bp.get("/history", endpoint="list")
def list_games():
    query = (
        select(GameSession)
        .filter_by(host_id=current_user.id, host_deleted_at=None)
        .order_by(GameSession.ended_at.desc(), GameSession.id.desc())
        .options(selectinload(GameSession.winners))
    )
    number = min(request.args.get("page", 1, type=int), 10**6)  # more overflows the database
    page = db.paginate(query, page=number, per_page=PER_PAGE, error_out=False)
    if page.page > 1 and not page.items:  # past the last page: show the last one
        page = db.paginate(query, page=page.pages or 1, per_page=PER_PAGE, error_out=False)
    return render_template("history/list.html", page=page)


@bp.get("/history/<int:id>")
def report(id):
    game = own_game(id)
    return render_template("history/report.html", game=game, report=build_report(game))


@bp.get("/history/<int:id>/results.csv")
def results_csv(id):
    game = own_game(id)
    out = io.StringIO()
    out.write("﻿")  # BOM: Excel reads the file as UTF-8 only with it
    csv.writer(out).writerows(csv_rows(game))
    filename = f"tapfire-{game.join_code}-{game.ended_at.astimezone(UTC):%Y-%m-%d}.csv"
    return Response(
        out.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@bp.post("/history/<int:id>/delete")
def delete(id):
    # Hidden, not deleted: the players' XP, stats and leaderboard places come from these rows.
    own_game(id).host_deleted_at = utcnow()
    db.session.commit()
    flash(t("flash.game_deleted"), "success")
    return redirect(url_for("history.list"))

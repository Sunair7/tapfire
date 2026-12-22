"""Quiz library and editor: the signed-in user's own quizzes. Other users' quizzes are 404."""

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from .. import db, limiter, login_manager
from ..i18n import t
from ..models import GameSession, Quiz, utcnow
from ..services.history import host_stats, play_counts, quiz_stats
from ..services.quiz_rules import editor_config, validate_quiz

bp = Blueprint("quiz", __name__)


@bp.before_request
def _require_login():
    if not current_user.is_authenticated:
        return login_manager.unauthorized()


def own_quiz(id):
    return db.first_or_404(select(Quiz).filter_by(id=id, owner_id=current_user.id))


def conflict():
    """Saved in another tab since this page loaded it: refuse, so neither edit is lost."""
    return jsonify(ok=False, errors=[{"path": "", "code": "conflict"}]), 409


def save(quiz, status):
    data = request.get_json(silent=True)
    if quiz.id and isinstance(data, dict):
        current = quiz.updated_at.isoformat()
        if data.get("updated_at", current) != current:
            return conflict()
    clean, errors = validate_quiz(data, existing_ids={q.id for q in quiz.questions})
    if errors:
        return jsonify(ok=False, errors=errors), 400
    if quiz.id:
        # Two saves at the same moment both pass the check above; only one matches this row.
        claimed = db.session.execute(
            db.update(Quiz)
            .where(Quiz.id == quiz.id, Quiz.updated_at == quiz.updated_at)
            .values(updated_at=utcnow())
            .execution_options(synchronize_session=False)
        )
        if not claimed.rowcount:
            db.session.rollback()
            return conflict()
    quiz.apply(clean)
    db.session.add(quiz)
    db.session.commit()
    return jsonify(
        ok=True, id=quiz.id, edit_url=url_for("quiz.edit", id=quiz.id), quiz=quiz.to_data()
    ), status


@bp.get("/quizzes", endpoint="list")
def list_quizzes():
    quizzes = db.session.scalars(
        select(Quiz)
        .filter_by(owner_id=current_user.id)
        .order_by(Quiz.updated_at.desc(), Quiz.id.desc())
        .options(selectinload(Quiz.questions))  # question_count without a query per quiz
    ).all()
    recent_games = db.session.scalars(
        select(GameSession)
        .filter_by(host_id=current_user.id, host_deleted_at=None)
        .order_by(GameSession.ended_at.desc(), GameSession.id.desc())
        .options(selectinload(GameSession.winners))
        .limit(5)
    ).all()
    return render_template(
        "quiz/list.html",
        quizzes=quizzes,
        stats=host_stats(current_user.id),
        recent_games=recent_games,
        play_counts=play_counts(current_user.id),
    )


@bp.get("/quizzes/new")
def new():
    return render_template(
        "quiz/edit.html", quiz=None, quiz_data=None, editor_config=editor_config()
    )


@bp.get("/quizzes/<int:id>/edit")
def edit(id):
    quiz = own_quiz(id)
    return render_template(
        "quiz/edit.html", quiz=quiz, quiz_data=quiz.to_data(), editor_config=editor_config()
    )


@bp.get("/quizzes/<int:id>/stats")
def stats(id):
    quiz = own_quiz(id)
    return render_template("quiz/stats.html", quiz=quiz, stats=quiz_stats(quiz))


@bp.post("/quizzes")
@limiter.limit("60 per minute")
def create():
    return save(Quiz(owner_id=current_user.id), 201)


@bp.post("/quizzes/<int:id>")
@limiter.limit("60 per minute")
def update(id):
    return save(own_quiz(id), 200)


@bp.post("/quizzes/<int:id>/delete")
def delete(id):
    db.session.delete(own_quiz(id))
    db.session.commit()
    flash(t("flash.quiz_deleted"), "success")
    return redirect(url_for("quiz.list"))

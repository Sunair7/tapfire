"""The Phase 2 migration, run with Flask-Migrate on a temporary SQLite file."""

from pathlib import Path

import flask_migrate
import pytest
from flask import Flask
from flask_migrate import Migrate
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

import app.models  # noqa: F401  (registers the tables on db.metadata)
from app import db

MIGRATIONS = str(Path(__file__).resolve().parents[1] / "migrations")
GAME_HISTORY = "dafebd30b94a"  # the revision before progression


@pytest.fixture
def migrated_app(tmp_path):
    # A bare app: create_app() would also set up sockets, and the testing config calls
    # create_all(), which the migration must do itself.
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{(tmp_path / 'tapfire.db').as_posix()}"
    db.init_app(app)
    Migrate(app, db, directory=MIGRATIONS, render_as_batch=True)
    with app.app_context():
        flask_migrate.upgrade(directory=MIGRATIONS)
        yield app
        db.session.remove()
        db.engine.dispose()  # Windows cannot delete an open file


def test_upgrade_creates_the_tables(migrated_app):
    insp = inspect(db.engine)
    assert set(insp.get_table_names()) == {
        "alembic_version", "users", "quizzes", "questions",
        "game_sessions", "participants", "answers", "badges", "user_badges",
    }  # fmt: skip
    assert {c["name"] for c in insp.get_columns("users")} == {
        "id", "username", "email", "password_hash", "xp", "level", "daily_streak",
        "last_played_on", "created_at",
    }  # fmt: skip
    assert {c["name"] for c in insp.get_columns("quizzes")} == {
        "id", "owner_id", "title", "description", "category", "is_public", "created_at",
        "updated_at",
    }  # fmt: skip
    assert {c["name"] for c in insp.get_columns("questions")} == {
        "id", "quiz_id", "position", "type", "text", "options", "correct", "time_limit",
        "points", "image_url",
    }  # fmt: skip
    fks = {t: insp.get_foreign_keys(t)[0] for t in ("quizzes", "questions")}
    assert fks["quizzes"]["referred_table"] == "users"
    assert fks["questions"]["referred_table"] == "quizzes"
    assert all(fk["options"].get("ondelete") == "CASCADE" for fk in fks.values())


def test_upgrade_creates_the_lower_username_unique_index(migrated_app):
    sql = db.session.scalar(
        text("SELECT sql FROM sqlite_master WHERE name = 'uq_users_username_lower'")
    )
    assert sql is not None and "UNIQUE" in sql and "lower(username)" in sql
    insert = text(
        "INSERT INTO users (username, email, password_hash, xp, level, daily_streak, created_at)"
        " VALUES (:u, :e, 'x', 0, 1, 0, '2026-01-01 00:00:00')"
    )
    db.session.execute(insert, {"u": "Bob", "e": "bob@example.com"})
    with pytest.raises(IntegrityError):
        db.session.execute(insert, {"u": "bOB", "e": "bob2@example.com"})


def test_models_match_the_migration(migrated_app):
    # Same as `flask db check`: autogenerate finds nothing to add or change.
    with pytest.warns(UserWarning, match="expression-based index"):
        flask_migrate.check(directory=MIGRATIONS)


def test_downgrade_drops_the_tables(migrated_app):
    flask_migrate.downgrade(directory=MIGRATIONS, revision="base")
    assert set(inspect(db.engine).get_table_names()) == {"alembic_version"}


def test_upgrade_creates_the_game_history_tables(migrated_app):
    insp = inspect(db.engine)
    assert {c["name"] for c in insp.get_columns("game_sessions")} == {
        "id", "quiz_id", "host_id", "join_code", "status", "title", "quiz_snapshot",
        "question_count", "questions_played", "player_count", "started_at", "ended_at",
        "category", "host_deleted_at",
    }  # fmt: skip
    assert {c["name"] for c in insp.get_columns("participants")} == {
        "id", "session_id", "user_id", "nickname", "score", "rank", "correct_count",
        "first_question", "answerable", "xp_earned", "joined_at", "claim_hash",
    }  # fmt: skip
    assert {c["name"] for c in insp.get_columns("answers")} == {
        "id", "participant_id", "question_index", "question_id", "choice", "correct",
        "time_taken_ms", "points_awarded",
    }  # fmt: skip
    nullable = {
        t: {c["name"] for c in insp.get_columns(t) if c["nullable"]}
        for t in ("game_sessions", "participants", "answers")
    }
    assert nullable == {
        "game_sessions": {"quiz_id", "category", "host_deleted_at"},
        "participants": {"user_id", "claim_hash"},
        "answers": {"question_id", "choice"},
    }
    fks = {
        (t, tuple(fk["constrained_columns"])): (fk["referred_table"], fk["options"].get("ondelete"))
        for t in ("game_sessions", "participants", "answers")
        for fk in insp.get_foreign_keys(t)
    }
    assert fks == {
        ("game_sessions", ("host_id",)): ("users", "CASCADE"),
        ("game_sessions", ("quiz_id",)): ("quizzes", "SET NULL"),
        ("participants", ("session_id",)): ("game_sessions", "CASCADE"),
        ("participants", ("user_id",)): ("users", "SET NULL"),
        ("answers", ("participant_id",)): ("participants", "CASCADE"),
    }  # question_id is deliberately not a foreign key


def test_downgrade_drops_progression_then_game_history(migrated_app):
    flask_migrate.downgrade(directory=MIGRATIONS, revision=GAME_HISTORY)
    insp = inspect(db.engine)
    assert set(insp.get_table_names()) == {
        "alembic_version", "users", "quizzes", "questions",
        "game_sessions", "participants", "answers",
    }  # fmt: skip
    assert "claim_hash" not in {c["name"] for c in insp.get_columns("participants")}
    flask_migrate.downgrade(directory=MIGRATIONS, revision="-1")
    assert set(inspect(db.engine).get_table_names()) == {
        "alembic_version", "users", "quizzes", "questions",
    }  # fmt: skip
    flask_migrate.upgrade(directory=MIGRATIONS)
    assert {"answers", "badges"} <= set(inspect(db.engine).get_table_names())


def test_badge_rows_match_the_rules(migrated_app):
    from app.services.progression import BADGES

    rows = db.session.execute(text("SELECT code FROM badges ORDER BY position")).scalars().all()
    assert tuple(rows) == BADGES


def test_user_badges_are_unique_per_user(migrated_app):
    insp = inspect(db.engine)
    uniques = [tuple(u["column_names"]) for u in insp.get_unique_constraints("user_badges")]
    indexes = [tuple(i["column_names"]) for i in insp.get_indexes("user_badges") if i["unique"]]
    assert ("user_id", "badge_id") in uniques + indexes


def test_upgrade_fills_old_games_category_from_their_quiz(migrated_app):
    flask_migrate.downgrade(directory=MIGRATIONS, revision=GAME_HISTORY)
    db.session.execute(
        text(
            "INSERT INTO users (id, username, email, password_hash, xp, level, daily_streak,"
            " created_at) VALUES (1, 'ana', 'ana@example.com', 'x', 0, 1, 0, '2026-01-01')"
        )
    )
    db.session.execute(
        text(
            "INSERT INTO quizzes (id, owner_id, title, description, category, is_public,"
            " created_at, updated_at) VALUES (5, 1, 'Q', '', 'math', 0, '2026-01-01', '2026-01-01')"
        )
    )
    game = (
        "INSERT INTO game_sessions (quiz_id, host_id, join_code, status, title, quiz_snapshot,"
        " question_count, questions_played, player_count, started_at, ended_at)"
        " VALUES (:quiz_id, 1, '123456', 'ended', 'T', '[]', 1, 1, 0, '2026-01-01', '2026-01-01')"
    )
    db.session.execute(text(game), {"quiz_id": 5})
    db.session.execute(text(game), {"quiz_id": None})  # its quiz was deleted
    db.session.commit()
    flask_migrate.upgrade(directory=MIGRATIONS)
    rows = db.session.execute(text("SELECT category FROM game_sessions ORDER BY id")).all()
    assert [r[0] for r in rows] == ["math", None]


def test_upgrade_counts_every_question_of_old_games_as_answerable(migrated_app):
    flask_migrate.downgrade(directory=MIGRATIONS, revision="639b120a3413")
    for sql in (
        "INSERT INTO users (id, username, email, password_hash, xp, level, daily_streak,"
        " created_at) VALUES (1, 'ana', 'ana@example.com', 'x', 0, 1, 0, '2026-01-01')",
        "INSERT INTO game_sessions (id, host_id, join_code, status, title, quiz_snapshot,"
        " question_count, questions_played, player_count, started_at, ended_at)"
        " VALUES (1, 1, '123456', 'ended', 'T', '[]', 6, 5, 2, '2026-01-01', '2026-01-01')",
        "INSERT INTO participants (session_id, nickname, score, rank, correct_count,"
        " first_question, xp_earned, joined_at) VALUES (1, 'Ana', 0, 1, 0, 0, 0, '2026-01-01'),"
        " (1, 'Bob', 0, 1, 0, 3, 0, '2026-01-01')",
    ):
        db.session.execute(text(sql))
    db.session.commit()
    flask_migrate.upgrade(directory=MIGRATIONS)
    rows = db.session.execute(text("SELECT answerable FROM participants ORDER BY id")).all()
    assert [r[0] for r in rows] == [5, 2]


def test_deleted_quiz_and_question_ids_are_never_reused(migrated_app):
    rows = db.session.execute(
        text("SELECT name FROM sqlite_master WHERE type = 'table' AND sql LIKE '%AUTOINCREMENT%'")
    )
    assert {r[0] for r in rows} == {"quizzes", "questions"}

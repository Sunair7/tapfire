"""scripts/seed_data.py on a migrated temporary SQLite file: a second run adds nothing."""

import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime

import flask_migrate
from flask import Flask
from flask_migrate import Migrate
from test_migration import MIGRATIONS
from test_sockets import ROOT

from app import db
from app.services.progression import level_for

TABLES = (
    "users",
    "quizzes",
    "questions",
    "game_sessions",
    "participants",
    "answers",
    "user_badges",
)


def counts(path):
    with sqlite3.connect(path) as con:
        return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in TABLES}


def test_seed_runs_twice_without_duplicates(tmp_path):
    path = tmp_path / "seed.db"
    url = f"sqlite:///{path.as_posix()}"
    app = Flask(__name__)
    app.config["SQLALCHEMY_DATABASE_URI"] = url
    db.init_app(app)
    Migrate(app, db, directory=MIGRATIONS, render_as_batch=True)
    with app.app_context():
        flask_migrate.upgrade(directory=MIGRATIONS)
        db.session.remove()
        db.engine.dispose()  # Windows cannot share the open file with the script

    env = {**os.environ, "DATABASE_URL": url, "APP_ENV": "development", "SEED_PASSWORD": "pw-1234"}

    def seed():
        done = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "seed_data.py")],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert done.returncode == 0, done.stderr
        assert "pw-1234" not in done.stdout
        return done.stdout

    seed()
    first = counts(path)
    assert first["users"] == 9 and first["quizzes"] == 4 and first["game_sessions"] == 10
    assert first["user_badges"] > 0

    out = seed()
    assert counts(path) == first
    assert "Demo players already exist" in out

    month_start = datetime.now(UTC).strftime("%Y-%m-01")
    with sqlite3.connect(path) as con:
        demo = con.execute("SELECT id FROM users WHERE username = 'demo'").fetchone()[0]
        assert con.execute("SELECT count(DISTINCT lower(username)) FROM users").fetchone()[0] == 9
        # Every game is hosted by demo, this month, and demo never plays in it.
        assert con.execute(
            "SELECT count(*) FROM game_sessions WHERE host_id != ? OR ended_at < ?",
            (demo, month_start),
        ).fetchone() == (0,)
        assert con.execute(
            "SELECT count(*) FROM participants WHERE user_id = ? OR user_id IS NULL", (demo,)
        ).fetchone() == (0,)
        # Accounts hold exactly the XP of their games, at the matching level.
        rows = con.execute(
            "SELECT u.username, u.xp, u.level, u.daily_streak, sum(p.xp_earned)"
            " FROM users u JOIN participants p ON p.user_id = u.id GROUP BY u.id"
        ).fetchall()
    assert len(rows) == 8
    for name, xp, level, streak, earned in rows:
        assert (xp, level) == (earned, level_for(earned)), name
        assert streak >= 1, name

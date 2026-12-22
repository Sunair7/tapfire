"""Database models: users, quizzes (docs/CONTRACT.md section 8), saved games (section 9) and
badges (section 10)."""

from datetime import UTC, datetime

from flask_login import UserMixin
from sqlalchemy import func
from werkzeug.security import check_password_hash, generate_password_hash

from . import db, login_manager
from .services.progression import BADGES

QUESTION_FIELDS = ("type", "text", "options", "correct", "time_limit", "points")


def utcnow():
    return datetime.now(UTC)


class UTCDateTime(db.TypeDecorator):
    """DateTime that always reads back timezone-aware in UTC (SQLite drops the zone)."""

    impl = db.DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return value.astimezone(UTC) if value is not None and value.tzinfo else value

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        # PostgreSQL answers in the connection's own time zone.
        return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(20), nullable=False)
    email = db.Column(db.String(254), nullable=False, unique=True)
    password_hash = db.Column(db.String(255), nullable=False)
    xp = db.Column(db.Integer, nullable=False, default=0)
    level = db.Column(db.Integer, nullable=False, default=1)
    daily_streak = db.Column(db.Integer, nullable=False, default=0)
    last_played_on = db.Column(db.Date)
    created_at = db.Column(UTCDateTime, nullable=False, default=utcnow)

    # The ORM deletes children itself: SQLite does not enforce ON DELETE CASCADE by default.
    quizzes = db.relationship("Quiz", back_populates="owner", cascade="all, delete-orphan")
    hosted_games = db.relationship(
        "GameSession", back_populates="host", cascade="all, delete-orphan"
    )
    badges = db.relationship("UserBadge", back_populates="user", cascade="all, delete-orphan")

    def set_password(self, password):
        self.password_hash = generate_password_hash(password, method="scrypt")

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


# Usernames are unique ignoring case; the database enforces it.
db.Index("uq_users_username_lower", func.lower(User.username), unique=True)


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


class Quiz(db.Model):
    __tablename__ = "quizzes"
    __table_args__ = {"sqlite_autoincrement": True}  # see Question

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title = db.Column(db.String(80), nullable=False)
    description = db.Column(db.String(300), nullable=False, default="")
    category = db.Column(db.String(20), nullable=False, default="general")
    is_public = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(UTCDateTime, nullable=False, default=utcnow)
    updated_at = db.Column(UTCDateTime, nullable=False, default=utcnow, onupdate=utcnow)

    owner = db.relationship("User", back_populates="quizzes")
    questions = db.relationship(
        "Question",
        back_populates="quiz",
        order_by="Question.position",
        cascade="all, delete-orphan",
    )
    # No delete cascade: deleting a quiz keeps its games. The ORM sets their quiz_id to NULL
    # itself, since SQLite does not enforce ON DELETE SET NULL by default.
    games = db.relationship("GameSession", back_populates="quiz")

    @property
    def question_count(self):
        return len(self.questions)

    def to_game_dict(self):
        """Same shape as DEMO_QUIZ, for a live game, plus each question's "id" (never sent to
        clients; saved games keep it as answers.question_id)."""
        return {
            "title": self.title,
            "category": self.category,
            "questions": [
                {"id": q.id, **{f: getattr(q, f) for f in QUESTION_FIELDS}} for q in self.questions
            ],
        }

    def to_data(self):
        """QuizData for the editor, with ids."""
        return {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "category": self.category,
            "updated_at": self.updated_at.isoformat(),
            "questions": self.to_game_dict()["questions"],
        }

    def apply(self, clean):
        """Save validate_quiz() output: questions with an id are updated in place, new ones
        added, missing ones deleted (delete-orphan). Positions follow the list order."""
        self.title = clean["title"]
        self.description = clean["description"]
        self.category = clean["category"]
        by_id = {q.id: q for q in self.questions}
        questions = []
        for position, data in enumerate(clean["questions"]):
            data = {"type": "mc", **data}  # a missing type means mc
            question = by_id.get(data["id"]) or Question()
            question.position = position
            for f in QUESTION_FIELDS:
                setattr(question, f, data[f])
            questions.append(question)
        self.questions = questions
        # Editing only questions leaves the quiz row unchanged, so onupdate would not fire.
        self.updated_at = utcnow()
        if self.id is None:
            self.created_at = self.updated_at


class Question(db.Model):
    __tablename__ = "questions"
    # Saved games keep question ids: a deleted id must never come back as another question.
    __table_args__ = {"sqlite_autoincrement": True}

    id = db.Column(db.Integer, primary_key=True)
    quiz_id = db.Column(
        db.Integer, db.ForeignKey("quizzes.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position = db.Column(db.Integer, nullable=False)
    type = db.Column(db.String(10), nullable=False, default="mc")
    text = db.Column(db.String(200), nullable=False)
    options = db.Column(db.JSON, nullable=False)
    correct = db.Column(db.JSON(none_as_null=True))  # null for a poll
    time_limit = db.Column(db.Integer, nullable=False)
    points = db.Column(db.Integer, nullable=False)
    image_url = db.Column(db.String(500))

    quiz = db.relationship("Quiz", back_populates="questions")


class GameSession(db.Model):
    """A finished game, saved from a GameRecord. Reports are computed from these rows."""

    __tablename__ = "game_sessions"

    id = db.Column(db.Integer, primary_key=True)
    quiz_id = db.Column(
        db.Integer, db.ForeignKey("quizzes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Indexed with ended_at below (the /history list), which also serves host_id lookups.
    host_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    join_code = db.Column(db.String(6), nullable=False)
    status = db.Column(db.String(10), nullable=False, default="ended")
    title = db.Column(db.String(80), nullable=False)
    category = db.Column(db.String(20))  # the quiz's category id; null for the demo quiz
    # A full copy of the questions as played: later quiz edits never change a report.
    quiz_snapshot = db.Column(db.JSON, nullable=False)
    question_count = db.Column(db.Integer, nullable=False)
    questions_played = db.Column(db.Integer, nullable=False)
    player_count = db.Column(db.Integer, nullable=False)
    started_at = db.Column(UTCDateTime, nullable=False)
    ended_at = db.Column(UTCDateTime, nullable=False)
    # Set when the host deletes the report. The rows stay: players' XP, profile stats and the
    # leaderboard are computed from them, and a host must not be able to wipe those.
    host_deleted_at = db.Column(UTCDateTime)

    host = db.relationship("User", back_populates="hosted_games")
    quiz = db.relationship("Quiz", back_populates="games")
    participants = db.relationship(
        "Participant",
        back_populates="session",
        order_by="(Participant.rank, Participant.id)",
        cascade="all, delete-orphan",
    )
    # Rank-1 rows only (ties share rank 1), so lists can show the winner without
    # loading every participant of every game.
    winners = db.relationship(
        "Participant",
        primaryjoin="and_(GameSession.id == Participant.session_id, Participant.rank == 1)",
        order_by="Participant.id",
        viewonly=True,
    )
    # No delete cascade: badges outlive the game. The ORM nulls game_session_id itself, since
    # SQLite does not enforce ON DELETE SET NULL by default.
    awarded_badges = db.relationship("UserBadge", back_populates="game_session")


db.Index("ix_game_sessions_host_id_ended_at", GameSession.host_id, GameSession.ended_at)


class Participant(db.Model):
    __tablename__ = "participants"

    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(
        db.Integer,
        db.ForeignKey("game_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    nickname = db.Column(db.String(16), nullable=False)
    score = db.Column(db.Integer, nullable=False)
    rank = db.Column(db.Integer, nullable=False)
    correct_count = db.Column(db.Integer, nullable=False)
    first_question = db.Column(db.Integer, nullable=False)
    # Quiz questions (not polls) from first_question to the last played: divides accuracy.
    answerable = db.Column(db.Integer, nullable=False, server_default="0")
    xp_earned = db.Column(db.Integer, nullable=False, default=0)
    # sha256 hex of an anonymous player's rejoin token, until they claim the XP (section 10).
    claim_hash = db.Column(db.String(64), index=True)
    joined_at = db.Column(UTCDateTime, nullable=False)

    session = db.relationship("GameSession", back_populates="participants")
    answers = db.relationship(
        "GameAnswer",
        back_populates="participant",
        order_by="GameAnswer.question_index",
        cascade="all, delete-orphan",
    )


# One seat per account per game, in the database too (claims race in several processes).
db.Index(
    "uq_participants_session_user",
    Participant.session_id,
    Participant.user_id,
    unique=True,
    sqlite_where=Participant.user_id.is_not(None),
    postgresql_where=Participant.user_id.is_not(None),
)


class GameAnswer(db.Model):
    __tablename__ = "answers"

    id = db.Column(db.Integer, primary_key=True)
    participant_id = db.Column(
        db.Integer, db.ForeignKey("participants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    question_index = db.Column(db.Integer, nullable=False)
    # Not a foreign key: reports outlive quiz edits that delete the question.
    question_id = db.Column(db.Integer)
    choice = db.Column(db.JSON)
    correct = db.Column(db.Boolean, nullable=False)
    time_taken_ms = db.Column(db.Integer, nullable=False)
    points_awarded = db.Column(db.Integer, nullable=False)

    participant = db.relationship("Participant", back_populates="answers")


class Badge(db.Model):
    """One row per progression.BADGES code. Names and descriptions live in en.json."""

    __tablename__ = "badges"

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(20), nullable=False, unique=True)
    position = db.Column(db.Integer, nullable=False)


@db.event.listens_for(Badge.__table__, "after_create")
def _insert_badges(table, connection, **_kw):
    # create_all() (tests) gets the same rows the migration inserts.
    connection.execute(table.insert(), [{"code": c, "position": i} for i, c in enumerate(BADGES)])


class UserBadge(db.Model):
    __tablename__ = "user_badges"
    __table_args__ = (db.UniqueConstraint("user_id", "badge_id"),)

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    badge_id = db.Column(db.Integer, db.ForeignKey("badges.id"), nullable=False)
    game_session_id = db.Column(
        db.Integer, db.ForeignKey("game_sessions.id", ondelete="SET NULL"), index=True
    )
    awarded_at = db.Column(UTCDateTime, nullable=False)

    user = db.relationship("User", back_populates="badges")
    badge = db.relationship("Badge")
    game_session = db.relationship("GameSession", back_populates="awarded_badges")

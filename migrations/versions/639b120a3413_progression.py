"""progression: badges, user badges, game category, claim hashes

Revision ID: 639b120a3413
Revises: dafebd30b94a
Create Date: 2026-12-16 18:14:53.710213

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "639b120a3413"
down_revision = "dafebd30b94a"
branch_labels = None
depends_on = None

# progression.BADGES as of this revision, in display order. Frozen here: a later change to
# BADGES needs its own migration.
BADGES = ("first_win", "streak_5", "speed_demon", "perfect_game", "games_10")


def upgrade():
    badges = op.create_table(
        "badges",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(length=20), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_badges")),
        sa.UniqueConstraint("code", name=op.f("uq_badges_code")),
    )
    op.bulk_insert(badges, [{"code": code, "position": i} for i, code in enumerate(BADGES)])

    op.create_table(
        "user_badges",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("badge_id", sa.Integer(), nullable=False),
        sa.Column("game_session_id", sa.Integer(), nullable=True),
        sa.Column("awarded_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["badge_id"], ["badges.id"], name=op.f("fk_user_badges_badge_id_badges")
        ),
        sa.ForeignKeyConstraint(
            ["game_session_id"],
            ["game_sessions.id"],
            name=op.f("fk_user_badges_game_session_id_game_sessions"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_badges_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_badges")),
        sa.UniqueConstraint("user_id", "badge_id", name=op.f("uq_user_badges_user_id")),
    )
    with op.batch_alter_table("user_badges", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_user_badges_game_session_id"), ["game_session_id"], unique=False
        )

    with op.batch_alter_table("game_sessions", schema=None) as batch_op:
        batch_op.add_column(sa.Column("category", sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column("host_deleted_at", sa.DateTime(timezone=True), nullable=True))
        # The (host_id, ended_at) index serves host_id lookups too.
        batch_op.drop_index(batch_op.f("ix_game_sessions_host_id"))
        batch_op.create_index(
            "ix_game_sessions_host_id_ended_at", ["host_id", "ended_at"], unique=False
        )

    # Old games get their quiz's category where the quiz still exists. No XP is backfilled.
    op.execute(
        "UPDATE game_sessions SET category ="
        " (SELECT quizzes.category FROM quizzes WHERE quizzes.id = game_sessions.quiz_id)"
        " WHERE quiz_id IS NOT NULL"
    )

    with op.batch_alter_table("participants", schema=None) as batch_op:
        batch_op.add_column(sa.Column("claim_hash", sa.String(length=64), nullable=True))
        batch_op.create_index(
            batch_op.f("ix_participants_claim_hash"), ["claim_hash"], unique=False
        )
        batch_op.create_index(
            "uq_participants_session_user",
            ["session_id", "user_id"],
            unique=True,
            sqlite_where=sa.text("user_id IS NOT NULL"),
            postgresql_where=sa.text("user_id IS NOT NULL"),
        )


def downgrade():
    with op.batch_alter_table("participants", schema=None) as batch_op:
        batch_op.drop_index("uq_participants_session_user")
        batch_op.drop_index(batch_op.f("ix_participants_claim_hash"))
        batch_op.drop_column("claim_hash")

    with op.batch_alter_table("game_sessions", schema=None) as batch_op:
        batch_op.drop_index("ix_game_sessions_host_id_ended_at")
        batch_op.create_index(batch_op.f("ix_game_sessions_host_id"), ["host_id"], unique=False)
        batch_op.drop_column("host_deleted_at")
        batch_op.drop_column("category")

    with op.batch_alter_table("user_badges", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_user_badges_game_session_id"))

    op.drop_table("user_badges")
    op.drop_table("badges")

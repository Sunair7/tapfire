"""polls: how many quiz questions each player could answer

Revision ID: f3f70aad8e6e
Revises: 639b120a3413
Create Date: 2026-12-22 13:39:15.949189

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "f3f70aad8e6e"
down_revision = "639b120a3413"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("participants", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("answerable", sa.Integer(), server_default="0", nullable=False)
        )

    # Games saved before this revision had no polls: every question counts.
    op.execute(
        "UPDATE participants SET answerable ="
        " (SELECT game_sessions.questions_played FROM game_sessions"
        " WHERE game_sessions.id = participants.session_id) - first_question"
    )


def downgrade():
    with op.batch_alter_table("participants", schema=None) as batch_op:
        batch_op.drop_column("answerable")

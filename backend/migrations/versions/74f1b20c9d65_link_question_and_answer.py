"""
Link assistant messages to their user questions for reliable statistics.
Revision ID: 74f1b20c9d65
Revises: 1998cb43511f
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "74f1b20c9d65"
down_revision: Union[str, Sequence[str], None] = "1998cb43511f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Nullable: old chat history remains untouched and usable.
    op.add_column("messages", sa.Column("question_message_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_messages_question_message_id",
        "messages", "messages", ["question_message_id"], ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_messages_question_message_id", "messages", ["question_message_id"]
    )
    op.create_check_constraint(
        "ck_messages_question_link_for_assistant", "messages",
        "question_message_id IS NULL OR role = 'assistant'",
    )
    op.create_index("ix_messages_role_created_at", "messages", ["role", "created_at"])


def downgrade() -> None:
    # IMPORTANT: downgrading loses the new question/answer link column.
    op.drop_index("ix_messages_role_created_at", table_name="messages")
    op.drop_constraint("ck_messages_question_link_for_assistant", "messages", type_="check")
    op.drop_constraint("uq_messages_question_message_id", "messages", type_="unique")
    op.drop_constraint("fk_messages_question_message_id", "messages", type_="foreignkey")
    op.drop_column("messages", "question_message_id")

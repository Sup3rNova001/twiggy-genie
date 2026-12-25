"""chat history

Revision ID: 0002_chat_history
Revises: 0001_baseline
Create Date: 2026-12-25

Adds the tables behind the chat history view. The baseline creates every table in the models, so a database
first built after this revision already has them: each step checks before it creates, which makes the
revision safe to run either way.
"""

import sqlalchemy as sa

from alembic import op

revision = "0002_chat_history"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("chat_threads"):
        op.create_table(
            "chat_threads",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("user_id", sa.String(length=32), nullable=False),
            sa.Column("thread_id", sa.String(length=64), nullable=False),
            sa.Column("title", sa.String(length=120), nullable=False),
            sa.Column("snippet", sa.String(length=200), nullable=False),
            sa.Column("message_count", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("user_id", "thread_id", name="uq_chat_threads_user_thread"),
        )
        op.create_index("ix_chat_threads_user_updated", "chat_threads", ["user_id", "updated_at"])
    if not inspector.has_table("chat_messages"):
        op.create_table(
            "chat_messages",
            sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
            sa.Column("thread_pk", sa.Integer(), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("role", sa.String(length=12), nullable=False),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("events", sa.JSON(), nullable=False),
            sa.Column("meta", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["thread_pk"], ["chat_threads.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("thread_pk", "seq", name="uq_chat_messages_thread_seq"),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("chat_messages"):
        op.drop_table("chat_messages")
    if inspector.has_table("chat_threads"):
        op.drop_table("chat_threads")

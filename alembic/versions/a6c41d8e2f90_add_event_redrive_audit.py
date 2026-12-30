"""add event redrive audit and cumulative processing attempts

Revision ID: a6c41d8e2f90
Revises: 91dc2b8a7f31
Create Date: 2026-12-29 21:50:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a6c41d8e2f90"
down_revision: Union[str, Sequence[str], None] = "91dc2b8a7f31"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "is_admin",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )
    op.add_column(
        "events",
        sa.Column(
            "processing_attempts_total",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.execute(
        "UPDATE events "
        "SET processing_attempts_total = processing_attempts"
    )
    op.create_check_constraint(
        "ck_events_processing_attempts_total",
        "events",
        "processing_attempts_total >= 0",
    )

    op.create_table(
        "event_redrives",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("outbox_message_id", sa.Integer(), nullable=True),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("actor_username", sa.String(length=50), nullable=False),
        sa.Column("prior_processing_attempts", sa.Integer(), nullable=False),
        sa.Column(
            "prior_outbox_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "prior_processing_attempts >= 0",
            name="ck_event_redrives_processing_attempts",
        ),
        sa.CheckConstraint(
            "prior_outbox_attempts >= 0",
            name="ck_event_redrives_outbox_attempts",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["events.id"],
            name="fk_event_redrives_event_id_events",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["outbox_message_id"],
            ["outbox_messages.id"],
            name="fk_event_redrives_outbox_message_id_outbox_messages",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name="fk_event_redrives_actor_user_id_users",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_event_redrives_event_id",
        "event_redrives",
        ["event_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_event_redrives_event_id", table_name="event_redrives")
    op.drop_table("event_redrives")
    op.drop_constraint(
        "ck_events_processing_attempts_total",
        "events",
        type_="check",
    )
    op.drop_column("events", "processing_attempts_total")
    op.drop_column("users", "is_admin")

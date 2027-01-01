"""add authentication attempt detection records and outbox support

Revision ID: f9e4c2b7a813
Revises: 72c3a6e19b4f
Create Date: 2027-01-01 19:25:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f9e4c2b7a813"
down_revision: Union[str, Sequence[str], None] = "72c3a6e19b4f"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "authentication_attempts",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("source", sa.String(length=100), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "outcome IN ('FAILURE', 'SUCCESS')",
            name="ck_authentication_attempts_outcome",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_authentication_attempts_user_id",
        "authentication_attempts",
        ["user_id"],
    )
    op.create_index(
        "ix_auth_attempts_user_outcome_created",
        "authentication_attempts",
        ["user_id", "outcome", "created_at"],
    )
    op.create_index(
        "ix_auth_attempts_source_outcome_created",
        "authentication_attempts",
        ["source", "outcome", "created_at"],
    )

    with op.batch_alter_table("outbox_messages") as batch_op:
        batch_op.drop_constraint(
            "ck_outbox_messages_kind",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_outbox_messages_event_or_alert",
            type_="check",
        )
        batch_op.add_column(
            sa.Column("authentication_attempt_id", sa.Integer(), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_outbox_messages_authentication_attempt_id",
            "authentication_attempts",
            ["authentication_attempt_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_index(
            "ix_outbox_messages_authentication_attempt_id",
            ["authentication_attempt_id"],
        )
        batch_op.create_check_constraint(
            "ck_outbox_messages_kind",
            "kind IN "
            "('PROCESS_EVENT', 'PROCESS_AUTH_ATTEMPT', 'INDEX_EVENT', "
            "'PUBLISH_EVENT', 'PUBLISH_ALERT')",
        )
        batch_op.create_check_constraint(
            "ck_outbox_messages_event_or_alert",
            "event_id IS NOT NULL OR "
            "(kind = 'PUBLISH_ALERT' AND alert_id IS NOT NULL) OR "
            "(kind = 'PROCESS_AUTH_ATTEMPT' "
            "AND authentication_attempt_id IS NOT NULL)",
        )


def downgrade() -> None:
    op.execute(
        sa.text(
            "DELETE FROM outbox_messages "
            "WHERE kind = 'PROCESS_AUTH_ATTEMPT'"
        )
    )

    with op.batch_alter_table("outbox_messages") as batch_op:
        batch_op.drop_constraint(
            "ck_outbox_messages_event_or_alert",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_outbox_messages_kind",
            type_="check",
        )
        batch_op.drop_index(
            "ix_outbox_messages_authentication_attempt_id"
        )
        batch_op.drop_constraint(
            "fk_outbox_messages_authentication_attempt_id",
            type_="foreignkey",
        )
        batch_op.drop_column("authentication_attempt_id")
        batch_op.create_check_constraint(
            "ck_outbox_messages_kind",
            "kind IN "
            "('PROCESS_EVENT', 'INDEX_EVENT', 'PUBLISH_EVENT', 'PUBLISH_ALERT')",
        )
        batch_op.create_check_constraint(
            "ck_outbox_messages_event_or_alert",
            "event_id IS NOT NULL OR "
            "(kind = 'PUBLISH_ALERT' AND alert_id IS NOT NULL)",
        )

    op.drop_index(
        "ix_auth_attempts_source_outcome_created",
        table_name="authentication_attempts",
    )
    op.drop_index(
        "ix_auth_attempts_user_outcome_created",
        table_name="authentication_attempts",
    )
    op.drop_index(
        "ix_authentication_attempts_user_id",
        table_name="authentication_attempts",
    )
    op.drop_table("authentication_attempts")

"""add API keys and eventless alert outbox support

Revision ID: 72c3a6e19b4f
Revises: f31a9b74c2e8
Create Date: 2027-01-01 16:20:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "72c3a6e19b4f"
down_revision: Union[str, Sequence[str], None] = "f31a9b74c2e8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
    )
    op.create_index("ix_api_keys_user_id", "api_keys", ["user_id"])

    with op.batch_alter_table("outbox_messages") as batch_op:
        batch_op.alter_column(
            "event_id",
            existing_type=sa.Integer(),
            nullable=True,
        )
        batch_op.create_check_constraint(
            "ck_outbox_messages_event_or_alert",
            "event_id IS NOT NULL OR "
            "(kind = 'PUBLISH_ALERT' AND alert_id IS NOT NULL)",
        )

    with op.batch_alter_table("event_redrives") as batch_op:
        batch_op.alter_column(
            "event_id",
            existing_type=sa.Integer(),
            nullable=True,
        )
        batch_op.create_check_constraint(
            "ck_event_redrives_event_or_outbox",
            "event_id IS NOT NULL OR outbox_message_id IS NOT NULL",
        )


def downgrade() -> None:
    op.execute(
        sa.text("DELETE FROM event_redrives WHERE event_id IS NULL")
    )
    op.execute(
        sa.text("DELETE FROM outbox_messages WHERE event_id IS NULL")
    )
    with op.batch_alter_table("event_redrives") as batch_op:
        batch_op.drop_constraint(
            "ck_event_redrives_event_or_outbox",
            type_="check",
        )
        batch_op.alter_column(
            "event_id",
            existing_type=sa.Integer(),
            nullable=False,
        )
    with op.batch_alter_table("outbox_messages") as batch_op:
        batch_op.drop_constraint(
            "ck_outbox_messages_event_or_alert",
            type_="check",
        )
        batch_op.alter_column(
            "event_id",
            existing_type=sa.Integer(),
            nullable=False,
        )
    op.drop_index("ix_api_keys_user_id", table_name="api_keys")
    op.drop_table("api_keys")

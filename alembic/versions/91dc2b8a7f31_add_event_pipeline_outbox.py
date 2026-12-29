"""add event processing state and transactional outbox

Revision ID: 91dc2b8a7f31
Revises: e7b2a9d14f0c
Create Date: 2026-12-29 20:22:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "91dc2b8a7f31"
down_revision: Union[str, Sequence[str], None] = "e7b2a9d14f0c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MARK_LEGACY_EVENTS_PROCESSED_SQL = """
UPDATE events
SET processing_status = 'PROCESSED'
WHERE processing_status = 'PENDING'
"""


def upgrade() -> None:
    op.add_column(
        "events",
        sa.Column(
            "processing_status",
            sa.String(length=20),
            server_default="PENDING",
            nullable=False,
        ),
    )
    op.add_column(
        "events",
        sa.Column(
            "processing_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    op.add_column(
        "events",
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "events",
        sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "events",
        sa.Column(
            "processing_lease_until",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "events",
        sa.Column("processing_token", sa.String(length=36), nullable=True),
    )
    op.add_column(
        "events",
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "events",
        sa.Column("last_processing_error", sa.String(length=1000), nullable=True),
    )
    op.create_check_constraint(
        "ck_events_processing_status",
        "events",
        "processing_status IN "
        "('PENDING', 'PROCESSING', 'PROCESSED', 'FAILED', 'DEAD_LETTER')",
    )
    op.create_check_constraint(
        "ck_events_processing_attempts",
        "events",
        "processing_attempts >= 0",
    )
    op.create_index(
        "ix_events_processing_retry",
        "events",
        ["processing_status", "next_retry_at"],
    )
    op.create_index(
        "ix_events_processing_lease",
        "events",
        ["processing_status", "processing_lease_until"],
    )

    op.create_table(
        "outbox_messages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.Integer(), nullable=False),
        sa.Column("alert_id", sa.Integer(), nullable=True),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("dedupe_key", sa.String(length=255), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="PENDING",
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("claim_token", sa.String(length=36), nullable=True),
        sa.Column("last_error", sa.String(length=1000), nullable=True),
        sa.CheckConstraint(
            "kind IN "
            "('PROCESS_EVENT', 'INDEX_EVENT', 'PUBLISH_EVENT', 'PUBLISH_ALERT')",
            name="ck_outbox_messages_kind",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'DISPATCHED', 'DEAD_LETTER')",
            name="ck_outbox_messages_status",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name="ck_outbox_messages_attempt_count",
        ),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["events.id"],
            name="fk_outbox_messages_event_id_events",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["alert_id"],
            ["alerts.id"],
            name="fk_outbox_messages_alert_id_alerts",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("dedupe_key", name="uq_outbox_messages_dedupe_key"),
    )
    op.create_index(
        "ix_outbox_messages_available",
        "outbox_messages",
        ["status", "available_at", "id"],
    )
    op.create_index(
        "ix_outbox_messages_lease",
        "outbox_messages",
        ["status", "lease_until"],
    )
    op.create_index(
        "ix_outbox_messages_event_id",
        "outbox_messages",
        ["event_id"],
    )
    op.create_index(
        "ix_outbox_messages_alert_id",
        "outbox_messages",
        ["alert_id"],
    )
    op.execute(sa.text(MARK_LEGACY_EVENTS_PROCESSED_SQL))


def downgrade() -> None:
    op.drop_index("ix_outbox_messages_alert_id", table_name="outbox_messages")
    op.drop_index("ix_outbox_messages_event_id", table_name="outbox_messages")
    op.drop_index("ix_outbox_messages_lease", table_name="outbox_messages")
    op.drop_index("ix_outbox_messages_available", table_name="outbox_messages")
    op.drop_table("outbox_messages")

    op.drop_index("ix_events_processing_lease", table_name="events")
    op.drop_index("ix_events_processing_retry", table_name="events")
    op.drop_constraint(
        "ck_events_processing_attempts",
        "events",
        type_="check",
    )
    op.drop_constraint(
        "ck_events_processing_status",
        "events",
        type_="check",
    )
    op.drop_column("events", "last_processing_error")
    op.drop_column("events", "processed_at")
    op.drop_column("events", "processing_token")
    op.drop_column("events", "processing_lease_until")
    op.drop_column("events", "processing_started_at")
    op.drop_column("events", "next_retry_at")
    op.drop_column("events", "processing_attempts")
    op.drop_column("events", "processing_status")

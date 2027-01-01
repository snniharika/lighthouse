"""add event metadata and ingestion idempotency key

Revision ID: f31a9b74c2e8
Revises: a6c41d8e2f90
Create Date: 2026-12-30 13:15:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f31a9b74c2e8"
down_revision: Union[str, Sequence[str], None] = "a6c41d8e2f90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "events",
        sa.Column("metadata", sa.JSON(), nullable=True),
    )
    op.add_column(
        "events",
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
    )
    op.create_index(
        "uq_events_user_id_idempotency_key",
        "events",
        ["user_id", "idempotency_key"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index(
        "uq_events_user_id_idempotency_key",
        table_name="events",
    )
    op.drop_column("events", "idempotency_key")
    op.drop_column("events", "metadata")

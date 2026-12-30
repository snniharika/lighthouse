"""add user_id to alerts

Revision ID: e7b2a9d14f0c
Revises: c3754929c584
Create Date: 2026-12-29 19:20:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e7b2a9d14f0c'
down_revision: Union[str, Sequence[str], None] = 'c3754929c584'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FK_ALERTS_USER_ID_USERS = 'fk_alerts_user_id_users'

# Backfill alerts.user_id ONLY when alerts.source_identifier maps to exactly
# one distinct events.user_id. Ambiguous (multiple users) and orphaned
# (no matching events) alerts remain NULL so ownership is never guessed.
BACKFILL_ALERTS_USER_ID_SQL = """
UPDATE alerts
SET user_id = single_owner.user_id
FROM (
    SELECT source, MIN(user_id) AS user_id
    FROM events
    GROUP BY source
    HAVING COUNT(DISTINCT user_id) = 1
) AS single_owner
WHERE alerts.source_identifier = single_owner.source
  AND alerts.user_id IS NULL
"""


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'alerts',
        sa.Column('user_id', sa.Integer(), nullable=True),
    )
    op.create_index(
        op.f('ix_alerts_user_id'),
        'alerts',
        ['user_id'],
        unique=False,
    )
    op.create_foreign_key(
        FK_ALERTS_USER_ID_USERS,
        'alerts',
        'users',
        ['user_id'],
        ['id'],
    )
    op.execute(sa.text(BACKFILL_ALERTS_USER_ID_SQL))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(
        FK_ALERTS_USER_ID_USERS,
        'alerts',
        type_='foreignkey',
    )
    op.drop_index(
        op.f('ix_alerts_user_id'),
        table_name='alerts',
    )
    op.drop_column('alerts', 'user_id')

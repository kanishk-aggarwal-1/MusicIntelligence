"""add jobs.updated_at heartbeat column

Running jobs bump updated_at on every progress update. get_job measures
staleness from it, so a long job that is still making progress is no longer
marked failed 4 minutes after it started.

Idempotent (IF NOT EXISTS) so it is safe to run against a database where the
column was already added manually.

Revision ID: 6b1d0e8f2c55
Revises: 4f2a9c1b7e30
"""

from typing import Sequence, Union

from alembic import op

revision: str = "6b1d0e8f2c55"
down_revision: Union[str, Sequence[str], None] = "4f2a9c1b7e30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE jobs ADD COLUMN IF NOT EXISTS updated_at TIMESTAMP WITHOUT TIME ZONE")


def downgrade() -> None:
    op.execute("ALTER TABLE jobs DROP COLUMN IF EXISTS updated_at")

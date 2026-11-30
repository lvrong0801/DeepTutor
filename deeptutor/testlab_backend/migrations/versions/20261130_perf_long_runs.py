"""Use a 64-bit duration for multi-day/multi-tier measurements."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261130_perf_long_runs"
down_revision = "20261129_perf_workers"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column("perf_runs", "duration_ms", existing_type=sa.Integer(),
                    type_=sa.BigInteger(), existing_nullable=True)


def downgrade():
    op.alter_column("perf_runs", "duration_ms", existing_type=sa.BigInteger(),
                    type_=sa.Integer(), existing_nullable=True)

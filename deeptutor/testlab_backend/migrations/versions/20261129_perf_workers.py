"""Associate a pressure host with a run without losing historical host snapshots."""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "20261129_perf_workers"
down_revision = "20261129_perf_domains"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("perf_runs", sa.Column("worker_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_perf_runs_worker_id_infra_target", "perf_runs", "infra_targets",
        ["worker_id"], ["id"], ondelete="SET NULL",
    )
    op.create_index("ix_perf_runs_worker_id", "perf_runs", ["worker_id"], unique=False)


def downgrade():
    op.drop_index("ix_perf_runs_worker_id", table_name="perf_runs")
    op.drop_constraint("fk_perf_runs_worker_id_infra_target", "perf_runs", type_="foreignkey")
    op.drop_column("perf_runs", "worker_id")

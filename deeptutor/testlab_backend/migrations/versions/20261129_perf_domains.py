"""Keep new LLM/business GPU monitor configurations in separate domains.

Revision ID: 20261129_perf_domains
Revises: 20261123_dsh_testcase_provider
Existing rows remain NULL and keep the legacy project-wide behaviour.
"""
import sqlalchemy as sa
from alembic import op

revision = "20261129_perf_domains"
down_revision = "20261123_dsh_testcase_provider"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("gpu_monitor_configs", sa.Column("category", sa.String(20), nullable=True))
    op.create_index("ix_gpu_monitor_configs_category", "gpu_monitor_configs", ["category"])


def downgrade() -> None:
    op.drop_index("ix_gpu_monitor_configs_category", table_name="gpu_monitor_configs")
    op.drop_column("gpu_monitor_configs", "category")

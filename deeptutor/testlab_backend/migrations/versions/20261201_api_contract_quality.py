"""Store confirmed OpenAPI revisions, scoped approvals and exploration evidence."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261201_api_contract"
down_revision = "20261130_perf_long_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_spec_versions",
        sa.Column("project_id", sa.UUID(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("spec", postgresql.JSONB(), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=32), nullable=False),
        sa.Column("import_id", sa.UUID(), nullable=True),
        sa.Column("contract_check", postgresql.JSONB(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "content_hash", "state", "import_id", name="uq_api_spec_version_content"),
    )
    op.create_index("ix_api_spec_versions_project_id", "api_spec_versions", ["project_id"])
    op.create_index("ix_api_spec_versions_state", "api_spec_versions", ["state"])
    op.create_index("ix_api_spec_versions_import_id", "api_spec_versions", ["import_id"])
    op.create_table(
        "api_contract_approvals",
        sa.Column("project_id", sa.UUID(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("spec_hash", sa.String(length=64), nullable=False),
        sa.Column("operation", sa.String(length=2080), nullable=False),
        sa.Column("change_key", sa.String(length=64), nullable=True),
        sa.Column("base_version_id", sa.UUID(), nullable=True),
        sa.Column("revision_version_id", sa.UUID(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("approved_by", sa.UUID(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_api_contract_approvals_project_id", "api_contract_approvals", ["project_id"])
    op.create_index("ix_api_contract_approvals_spec_hash", "api_contract_approvals", ["spec_hash"])
    op.create_index("ix_api_contract_approvals_change_key", "api_contract_approvals", ["change_key"])
    op.create_table(
        "api_contract_exploration_runs",
        sa.Column("project_id", sa.UUID(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("spec_version_id", sa.UUID(), sa.ForeignKey("api_spec_versions.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("environment", sa.String(length=256), nullable=False),
        sa.Column("base_url", sa.String(length=2048), nullable=False),
        sa.Column("auth_dataset_id", sa.String(length=256), nullable=False),
        sa.Column("operations", postgresql.JSONB(), nullable=False),
        sa.Column("policy", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("report", postgresql.JSONB(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_api_contract_exploration_runs_project_id", "api_contract_exploration_runs", ["project_id"])
    op.create_index("ix_api_contract_exploration_runs_spec_version_id", "api_contract_exploration_runs", ["spec_version_id"])
    op.create_index("ix_api_contract_exploration_runs_status", "api_contract_exploration_runs", ["status"])


def downgrade() -> None:
    raise RuntimeError("Restore a pre-migration backup instead of deleting contract evidence.")

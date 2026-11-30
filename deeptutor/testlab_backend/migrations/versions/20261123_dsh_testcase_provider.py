"""Add run-scoped DSH Provider grants, idempotency and Host receipts.

Revision ID: 20261123_dsh_testcase_provider
Revises: 20261121_web_cleanup

The composition remains off by default. This file is not run automatically by
this change; production operators must inspect and apply it explicitly.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261123_dsh_testcase_provider"
down_revision = "20261121_web_cleanup"
branch_labels = None
depends_on = None


def upgrade() -> None:
    timestamp = sa.DateTime(timezone=True)
    uuid = postgresql.UUID(as_uuid=True)
    op.create_table(
        "dsh_domain_run_grants",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("run_id", sa.String(128), nullable=False),
        sa.Column("session_id", sa.String(128), nullable=False),
        sa.Column("domain", sa.String(32), nullable=False),
        sa.Column("plugin_id", sa.String(128), nullable=False),
        sa.Column("project_id", uuid, sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("user_id", uuid, sa.ForeignKey("users.id"), nullable=False),
        sa.Column("operations", postgresql.JSONB(), nullable=False),
        sa.Column("issued_at", timestamp, nullable=False),
        sa.Column("expires_at", timestamp, nullable=False),
        sa.Column("revoked_at", timestamp, nullable=True),
        sa.Column("created_at", timestamp, nullable=False),
        sa.CheckConstraint("length(run_id) > 0 AND length(session_id) > 0", name="chk_dsh_grant_binding"),
        sa.UniqueConstraint("run_id"),
    )
    op.create_index("ix_dsh_domain_run_grants_session_id", "dsh_domain_run_grants", ["session_id"])
    op.create_index("ix_dsh_domain_run_grants_project_id", "dsh_domain_run_grants", ["project_id"])
    op.create_index("ix_dsh_domain_run_grants_user_id", "dsh_domain_run_grants", ["user_id"])
    op.create_index("ix_dsh_domain_run_grants_expires_at", "dsh_domain_run_grants", ["expires_at"])
    op.create_table(
        "dsh_domain_operation_calls",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("grant_id", uuid, sa.ForeignKey("dsh_domain_run_grants.id"), nullable=False),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("idempotency_key", uuid, nullable=False),
        sa.Column("request_id", uuid, nullable=False),
        sa.Column("tool_call_id", sa.String(256), nullable=False),
        sa.Column("arguments_hash", sa.String(64), nullable=False),
        sa.Column("canonical_arguments", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("result_test_case", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", timestamp, nullable=False),
        sa.Column("committed_at", timestamp, nullable=True),
        sa.CheckConstraint("status IN ('pending', 'committed')", name="chk_dsh_operation_status"),
        sa.UniqueConstraint("grant_id", "operation", "idempotency_key", name="uq_dsh_operation_idempotency"),
        sa.UniqueConstraint("grant_id", "operation", "request_id", name="uq_dsh_operation_request"),
    )
    op.create_index("ix_dsh_domain_operation_calls_grant_id", "dsh_domain_operation_calls", ["grant_id"])
    op.create_table(
        "dsh_domain_event_receipts",
        sa.Column("id", uuid, primary_key=True),
        sa.Column("grant_id", uuid, sa.ForeignKey("dsh_domain_run_grants.id"), nullable=False),
        sa.Column("run_id", sa.String(128), nullable=False),
        sa.Column("session_id", sa.String(128), nullable=False),
        sa.Column("domain", sa.String(32), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("tool_call_id", sa.String(128), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        sa.Column("envelope", postgresql.JSONB(), nullable=False),
        sa.Column("received_at", timestamp, nullable=False),
        sa.CheckConstraint("seq >= 0", name="chk_dsh_event_seq"),
        sa.UniqueConstraint("grant_id", "session_id", "domain", "seq", "event_type", name="uq_dsh_event_identity"),
        sa.UniqueConstraint("grant_id", "seq", "tool_call_id", name="uq_dsh_event_call"),
    )
    op.create_index("ix_dsh_domain_event_receipts_grant_id", "dsh_domain_event_receipts", ["grant_id"])
    op.create_table(
        "dsh_domain_bridge_cursors",
        sa.Column("run_id", sa.String(128), sa.ForeignKey("dsh_domain_run_grants.run_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("latest_observed_seq", sa.BigInteger(), nullable=False),
        sa.Column("ack_seq", sa.BigInteger(), nullable=False),
        sa.Column("next_offset", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", timestamp, nullable=False),
        sa.CheckConstraint("latest_observed_seq >= -1 AND ack_seq >= -1 AND next_offset >= 0", name="chk_dsh_cursor_watermarks"),
    )


def downgrade() -> None:
    for table in ("dsh_domain_bridge_cursors", "dsh_domain_event_receipts", "dsh_domain_operation_calls", "dsh_domain_run_grants"):
        op.drop_table(table)

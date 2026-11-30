"""Preserve shared Web aggregate results when a scene suite is cleaned.

Revision ID: 20261121_web_cleanup
Revises: 20260727_api_scene_order
"""

import sqlalchemy as sa
from alembic import op

revision = "20261121_web_cleanup"
down_revision = "20260727_api_scene_order"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("web_test_runs", "web_test_results"):
        constraint = f"{table}_web_test_id_fkey"
        op.execute(sa.text(
            f"ALTER TABLE {table} ALTER COLUMN web_test_id DROP NOT NULL"
        ))
        op.execute(sa.text(
            f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {constraint}"
        ))
        op.create_foreign_key(
            constraint, table, "web_tests", ["web_test_id"], ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    # A downgrade cannot reconstruct discarded historical suite references.
    # Refuse it when shared results exist rather than deleting their evidence.
    raise RuntimeError(
        "This zero-data-loss migration cannot reconstruct discarded suite references; "
        "restore the pre-migration database backup instead of downgrading."
    )

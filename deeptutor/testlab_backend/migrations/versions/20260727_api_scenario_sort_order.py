"""Add the API scenario ordering column without reordering other scene groups.

Revision ID: 20260727_api_scene_order
Revises: 20261120_skill_evolution

The existing database applied ordering before the Web cleanup migration.
Keep this dependency order without rerunning either schema change.
"""

import sqlalchemy as sa
from alembic import op

revision = "20260727_api_scene_order"
down_revision = "20261120_skill_evolution"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "api_scenarios",
        sa.Column("sort_order", sa.Integer(), nullable=True),
    )
    # Only fill the known initial order for this unchanged migration. Concurrent
    # application writes must be stopped during deployment and the migration must
    # be applied in its own transaction, not combined with unrelated migrations.
    op.execute(
        """
        WITH ranked AS (
            SELECT id, ROW_NUMBER() OVER (
                PARTITION BY COALESCE(folder_id::text, '')
                ORDER BY created_at ASC, id ASC
            ) AS position
            FROM api_scenarios
        )
        UPDATE api_scenarios AS scenario
        SET sort_order = ranked.position
        FROM ranked
        WHERE ranked.id = scenario.id
          AND scenario.sort_order IS NULL
        """
    )
    op.create_index(
        "ix_api_scenarios_folder_sort_order",
        "api_scenarios",
        ["project_id", "folder_id", "sort_order"],
    )


def downgrade() -> None:
    op.drop_index("ix_api_scenarios_folder_sort_order", table_name="api_scenarios")
    op.drop_column("api_scenarios", "sort_order")

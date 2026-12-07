"""Persist backend-owned API case generation payload and event history.

This migration deliberately does not renumber or delete user cases. Add the
project-local uniqueness constraint only after reviewing existing duplicates.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261204_api_case_runtime"
down_revision = "20261201_api_contract"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("api_case_gen_backend_owner"):
        op.create_table(
            "api_case_gen_backend_owner",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("generation", sa.Integer(), nullable=False),
            sa.Column("owner_id", sa.String(length=64), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        )
    else:
        # Development create_all may have created only this runtime table.
        # Accept that exact, empty schema, but never silently adopt unknown data.
        expected = {
            "id": ("INTEGER", False, None),
            "generation": ("INTEGER", False, None),
            "owner_id": ("VARCHAR", False, 64),
            "expires_at": ("TIMESTAMP", False, None),
        }
        actual = {
            column["name"]: (
                type(column["type"]).__name__,
                column["nullable"],
                getattr(column["type"], "length", None),
            )
            for column in inspector.get_columns("api_case_gen_backend_owner")
        }
        if actual != expected or inspector.get_pk_constraint(
            "api_case_gen_backend_owner",
        ).get("constrained_columns") != ["id"]:
            raise RuntimeError(
                f"已有 API 生成宿主表结构不匹配，请恢复备份后核对：{actual!r}",
            )
        if bind.execute(sa.text(
            "SELECT COUNT(*) FROM api_case_gen_backend_owner",
        )).scalar_one() != 0:
            raise RuntimeError("已有 API 生成宿主租约，请先核对活跃 backend 与租约来源")
    op.execute(
        "INSERT INTO api_case_gen_backend_owner "
        "(id, generation, owner_id, expires_at) "
        "VALUES (1, 0, 'migration', '1970-01-01T00:00:00+00')"
    )
    op.add_column("api_case_gen_task_state", sa.Column("owner_id", sa.String(length=64), nullable=True))
    op.add_column("api_case_gen_task_state", sa.Column("generation", sa.Integer(), nullable=True))
    op.execute("UPDATE api_case_gen_task_state SET owner_id = 'migration', generation = 0")
    op.alter_column("api_case_gen_task_state", "owner_id", nullable=False)
    op.alter_column("api_case_gen_task_state", "generation", nullable=False)
    op.add_column("api_case_gen_task_state", sa.Column("payload", postgresql.JSONB(), nullable=True))
    op.add_column(
        "api_case_gen_task_state",
        sa.Column("events", postgresql.JSONB(), server_default="[]", nullable=False),
    )
    op.add_column(
        "api_case_gen_task_state",
        sa.Column("event_seq", sa.Integer(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("api_case_gen_task_state", "generation")
    op.drop_column("api_case_gen_task_state", "owner_id")
    op.drop_table("api_case_gen_backend_owner")
    op.drop_column("api_case_gen_task_state", "event_seq")
    op.drop_column("api_case_gen_task_state", "events")
    op.drop_column("api_case_gen_task_state", "payload")

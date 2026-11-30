"""
API 用例模型

由 API 用例设计管线生成(或手工创建)的接口测试用例。
字段与团队 Excel 13 列格式对齐,另含脚本落盘与执行关联。
"""

from typing import Optional
from uuid import UUID as PyUUID

from sqlalchemy import Boolean, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, TimestampMixin, UUIDMixin


class APICase(Base, UUIDMixin, TimestampMixin):
    """API 用例库用例"""

    __tablename__ = "api_cases"
    __table_args__ = {"comment": "API 用例库表"}

    project_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    task_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True, comment="生成任务 ID"
    )
    case_no: Mapped[str | None] = mapped_column(
        String(50), nullable=True, index=True, comment="用例编号,如 AC-001(项目内自动递增)"
    )
    endpoint_ids: Mapped[list] = mapped_column(
        JSONB, default=list, nullable=False, comment="关联接口 ID 列表(场景用例为多个)"
    )
    is_scenario: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, comment="是否多接口组合场景用例"
    )
    api_test_id: Mapped[PyUUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("api_tests.id", ondelete="SET NULL"),
        nullable=True,
        comment="关联 API 测试套件(执行统计)",
    )
    script_path: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="pytest 脚本相对路径(workspace/apitest 下)"
    )

    title: Mapped[str] = mapped_column(String(500), nullable=False, comment="测试目的")
    module: Mapped[str | None] = mapped_column(
        String(200), nullable=True, index=True, comment="所属模块(接口所在文件夹)"
    )
    sub_module: Mapped[str | None] = mapped_column(String(300), nullable=True, comment="二级菜单")
    scenario: Mapped[str | None] = mapped_column(
        String(200), nullable=True, index=True, comment="测试场景(业务场景名,如 登录场景)"
    )
    feature_point: Mapped[str | None] = mapped_column(String(300), nullable=True, comment="功能点")
    case_type: Mapped[str] = mapped_column(
        String(50), default="接口/正常", nullable=False,
        comment="接口/正常、接口/边界、接口/异常、接口/鉴权、接口/场景",
    )
    priority: Mapped[str] = mapped_column(
        String(10), default="P1", nullable=False, index=True
    )
    preconditions: Mapped[str | None] = mapped_column(Text, nullable=True)
    steps: Mapped[list] = mapped_column(
        JSONB, default=list, nullable=False, comment="[{action, expected}]"
    )
    expected_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    test_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    related_interface: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="关联接口,METHOD /path"
    )
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注/设计方法")
    status: Mapped[str] = mapped_column(
        String(20), default="draft", nullable=False, index=True,
        comment="draft/adopted/archived",
    )
    script_stale: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False,
        comment="用例内容修改后脚本待重新生成",
    )

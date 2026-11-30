"""
AI 用例设计功能域模型

支撑四个子页面的数据模型:
- 用例设计   → TCAnalysisBatch / TCScenario / TCTask / TCTaskEvent
- 测试点评审 → TCTestPoint
- 用例库     → TCLibraryCase
- 用例文档   → TCDocument
"""

from datetime import datetime
from uuid import UUID as PyUUID

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from deeptutor.testlab_backend.models.base import Base, TimestampMixin, UUIDMixin


class TCAnalysisBatch(Base, UUIDMixin, TimestampMixin):
    """分析批次:一次「用例设计」运行的产物容器"""

    __tablename__ = "tc_analysis_batches"
    __table_args__ = {"comment": "AI 用例设计分析批次表"}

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
        index=True,
    )
    objective: Mapped[str] = mapped_column(Text, nullable=False, comment="测试目标")
    mode: Mapped[str] = mapped_column(
        String(20), default="review", nullable=False,
        comment="生成方式: review=先提取测试点供评审, direct=直接生成用例",
    )
    status: Mapped[str] = mapped_column(
        String(20), default="running", nullable=False, index=True,
        comment="running/done/cancelled/error",
    )
    sources: Mapped[list] = mapped_column(
        JSONB, default=list, nullable=False,
        comment="生成来源 [{kind, payload}]",
    )
    requested_count: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False, comment="期望数量,0=自动",
    )
    case_types: Mapped[list] = mapped_column(
        JSONB, default=list, nullable=False, comment="用例类型混合",
    )
    per_type_counts: Mapped[dict] = mapped_column(
        JSONB, default=dict, nullable=False, comment="每类型指定数量",
    )
    priority_bias: Mapped[str] = mapped_column(
        String(10), default="", nullable=False, comment="优先级倾向,空=自动分配",
    )
    scenario_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    point_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    case_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    task_id: Mapped[PyUUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True, comment="关联的最近任务 ID",
    )
    case_version: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True,
        comment="本批产出测试点/用例归入的项目版本号;空表示历史未归档批次",
    )

    scenarios: Mapped[list["TCScenario"]] = relationship(
        "TCScenario", back_populates="batch", cascade="all, delete-orphan",
        order_by="TCScenario.seq",
    )
    points: Mapped[list["TCTestPoint"]] = relationship(
        "TCTestPoint", back_populates="batch", cascade="all, delete-orphan",
    )


class TCScenario(Base, UUIDMixin):
    """业务场景:分析批次内建模出的测试场景"""

    __tablename__ = "tc_scenarios"
    __table_args__ = {"comment": "AI 用例设计场景表"}

    batch_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tc_analysis_batches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    seq: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    module: Mapped[str | None] = mapped_column(String(200), nullable=True)
    flow_kind: Mapped[str] = mapped_column(
        String(20), default="main", nullable=False, comment="main/exception",
    )
    actors: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)

    batch: Mapped["TCAnalysisBatch"] = relationship("TCAnalysisBatch", back_populates="scenarios")
    points: Mapped[list["TCTestPoint"]] = relationship(
        "TCTestPoint", back_populates="scenario",
    )


class TCTestPoint(Base, UUIDMixin, TimestampMixin):
    """测试点:可评审、带溯源引用的最小测试意图单元"""

    __tablename__ = "tc_test_points"
    __table_args__ = {"comment": "测试点表"}

    batch_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tc_analysis_batches.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    scenario_id: Mapped[PyUUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tc_scenarios.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    module: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    intent: Mapped[str | None] = mapped_column(Text, nullable=True, comment="测试意图")
    test_category: Mapped[str] = mapped_column(
        String(30), default="functional", nullable=False,
        comment="functional/ui/api/performance/security",
    )
    priority_suggested: Mapped[str] = mapped_column(
        String(10), default="P2", nullable=False, comment="P0~P3",
    )
    design_methods: Mapped[list] = mapped_column(
        JSONB, default=list, nullable=False, comment="设计方法 [等价类/边界值/场景法/判定表/错误推测]",
    )
    source_quotes: Mapped[list] = mapped_column(
        JSONB, default=list, nullable=False,
        comment="溯源引用 [{kind, source, quote}]",
    )
    review_state: Mapped[str] = mapped_column(
        String(20), default="pending", nullable=False, index=True,
        comment="pending/approved/edited/rejected",
    )
    review_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    expert_verdict: Mapped[str | None] = mapped_column(
        String(20), nullable=True, comment="专家评审结论 approve/reject/uncertain",
    )
    expert_comment: Mapped[str | None] = mapped_column(Text, nullable=True)
    expert_reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    is_manual: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    case_version: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True,
        comment="所属版本号(继承自本批次;空=历史数据)",
    )

    batch: Mapped["TCAnalysisBatch"] = relationship("TCAnalysisBatch", back_populates="points")
    scenario: Mapped["TCScenario | None"] = relationship("TCScenario", back_populates="points")


class TCLibraryCase(Base, UUIDMixin, TimestampMixin):
    """用例库用例:由测试点生成(或手工创建)的可导出用例"""

    __tablename__ = "tc_library_cases"
    __table_args__ = {"comment": "AI 生成用例库表"}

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
    batch_id: Mapped[PyUUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tc_analysis_batches.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    case_no: Mapped[str | None] = mapped_column(
        String(50), nullable=True, index=True, comment="用例编号,如 TC-0001(项目内自动递增)",
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False, comment="测试目的")
    module: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True, comment="所属模块")
    sub_module: Mapped[str | None] = mapped_column(String(300), nullable=True, comment="二级菜单")
    feature_point: Mapped[str | None] = mapped_column(String(300), nullable=True, comment="功能点")
    case_type: Mapped[str] = mapped_column(
        String(30), default="functional", nullable=False,
        comment="functional/boundary/exception/scenario/ui/api/performance/security",
    )
    test_category: Mapped[str] = mapped_column(
        String(30), default="functional", nullable=False,
    )
    priority: Mapped[str] = mapped_column(String(10), default="P2", nullable=False, index=True)
    design_methods: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    preconditions: Mapped[str | None] = mapped_column(Text, nullable=True)
    steps: Mapped[list] = mapped_column(
        JSONB, default=list, nullable=False, comment="[{action, expected}]",
    )
    expected_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    test_data: Mapped[str | None] = mapped_column(Text, nullable=True, comment="测试数据")
    related_interface: Mapped[str | None] = mapped_column(
        String(500), nullable=True, comment="关联接口/依赖",
    )
    case_version: Mapped[int | None] = mapped_column(
        Integer, nullable=True, index=True,
        comment="所属版本号(引用项目当前用例版本;空=历史数据未归档)",
    )
    remarks: Mapped[str | None] = mapped_column(Text, nullable=True, comment="备注")
    requirement_ref: Mapped[str | None] = mapped_column(Text, nullable=True, comment="关联需求")
    source_quotes: Mapped[list] = mapped_column(JSONB, default=list, nullable=False)
    point_ids: Mapped[list] = mapped_column(JSONB, default=list, nullable=False, comment="关联测试点 ID")
    status: Mapped[str] = mapped_column(
        String(20), default="draft", nullable=False, index=True,
        comment="draft/adopted/archived",
    )
    requirement_changed: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False, comment="需求已变更标记",
    )


class TCDocument(Base, UUIDMixin, TimestampMixin):
    """用例文档(Markdown 草稿)"""

    __tablename__ = "tc_documents"
    __table_args__ = {"comment": "用例文档表"}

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
    title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source: Mapped[str] = mapped_column(
        String(20), default="manual", nullable=False, comment="manual/template/import",
    )
    template_key: Mapped[str | None] = mapped_column(String(50), nullable=True)


class TCTask(Base, UUIDMixin, TimestampMixin):
    """生成任务:analyze/generate/expert_review 的执行记录"""

    __tablename__ = "tc_tasks"
    __table_args__ = {"comment": "AI 用例设计任务表"}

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
        index=True,
    )
    kind: Mapped[str] = mapped_column(
        String(30), nullable=False, comment="analyze/generate/expert_review",
    )
    status: Mapped[str] = mapped_column(
        String(20), default="pending", nullable=False, index=True,
        comment="pending/running/done/error/cancelled",
    )
    payload: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False, comment="任务入参")
    result: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False, comment="任务结果摘要")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    events: Mapped[list["TCTaskEvent"]] = relationship(
        "TCTaskEvent", back_populates="task", cascade="all, delete-orphan",
        order_by="TCTaskEvent.seq",
    )


class TCTaskEvent(Base, UUIDMixin):
    """任务事件流水:SSE 重放与实时推送的统一来源"""

    __tablename__ = "tc_task_events"
    __table_args__ = {"comment": "AI 用例设计任务事件表"}

    task_id: Mapped[PyUUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tc_tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(40), nullable=False)
    data: Mapped[dict] = mapped_column(JSONB, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False,
    )

    task: Mapped["TCTask"] = relationship("TCTask", back_populates="events")

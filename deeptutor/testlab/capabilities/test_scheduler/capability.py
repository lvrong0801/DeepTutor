"""定时测试任务 Capability（方案 A：远程委托）。

委托给 ai-automatic-test-platform 的 ``scheduler_agent``：用自然语言管理
测试平台「测试计划」页的定时测试任务（创建/更新/启停/查看）。

注意：SchedulerAgentContext 不接收 enable_rag，SUPPORTS_RAG=False。
"""

from __future__ import annotations

from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.testlab.capabilities.test_scheduler.config import (
    TestSchedulerRequestConfig,
)
from deeptutor.testlab.remote_capability import RemoteLangGraphCapability


class TestSchedulerCapability(RemoteLangGraphCapability):
    manifest = builtin_capability_manifest("test_scheduler")

    ASSISTANT_ID = "scheduler_agent"
    CONFIG_MODEL = TestSchedulerRequestConfig
    RUN_STAGE = "executing"
    SUPPORTS_RAG = False

    def empty_requirement_message(self, zh: bool) -> str:
        return (
            "请先描述定时任务需求，例如：每周一 9:00 自动执行登录套件并邮件通知。"
            if zh
            else "Describe the scheduled task, e.g.: run the login suite every Monday at 09:00 with an email notice."
        )


__all__ = ["TestSchedulerCapability", "TestSchedulerRequestConfig"]

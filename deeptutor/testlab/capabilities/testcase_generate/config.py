"""testcase_generate 的每请求配置模型。

字段允许为空：空值由 Capability 运行时回落到 ``TestlabSettings``，
这样 CLI ``--config``、Web 表单、环境变量三种入口可以逐层覆盖。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from deeptutor.testlab.base_config import RemoteAgentRequestConfig


class TestcaseGenerateRequestConfig(RemoteAgentRequestConfig):
    template_type: Literal["test_case", "test_case_bdd"] = Field(
        default="test_case",
        description="用例模板：普通步骤（test_case）或 BDD（test_case_bdd）",
    )


def validate_testcase_generate_config(
    raw_config: dict[str, Any] | None,
) -> TestcaseGenerateRequestConfig:
    return TestcaseGenerateRequestConfig.model_validate(raw_config or {})


__all__ = ["TestcaseGenerateRequestConfig", "validate_testcase_generate_config"]

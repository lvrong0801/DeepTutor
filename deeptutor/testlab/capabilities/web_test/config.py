"""web_test 的每请求配置模型（与 WebAgentContext 对齐，无 RAG 字段）。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class WebTestRequestConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    project_identifier: str | None = Field(
        default=None, description="测试平台的项目标识，如 PR-0001；缺省用 TestlabSettings"
    )
    folder_id: str | None = Field(
        default=None, description="资产写入的目录 ID；缺省用 TestlabSettings"
    )
    langgraph_base_url: str | None = Field(
        default=None, description="覆盖默认 LangGraph Server 地址（调试用）"
    )


def validate_web_test_config(
    raw_config: dict[str, Any] | None,
) -> WebTestRequestConfig:
    return WebTestRequestConfig.model_validate(raw_config or {})


__all__ = ["WebTestRequestConfig", "validate_web_test_config"]

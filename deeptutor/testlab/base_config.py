"""远程测试域 Capability 的共享请求配置基类。

各测试域的 LangGraph agent context 高度同构
（project_identifier / folder_id / current_user_id / enable_rag），
因此每请求配置也收敛到同一个基类；单域特有字段由子类追加。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class RemoteAgentRequestConfig(BaseModel):
    """远程 agent 调用的通用配置；单域 Capability 可继承后追加专有字段。"""

    model_config = ConfigDict(extra="ignore")

    project_identifier: str | None = Field(
        default=None, description="测试平台的项目标识，如 PR-0001；缺省用 TestlabSettings"
    )
    folder_id: str | None = Field(
        default=None, description="资产写入的目录 ID；缺省用 TestlabSettings"
    )
    enable_rag: bool = Field(
        default=True, description="远程 agent 是否启用知识库检索（仅支持的域生效）"
    )
    langgraph_base_url: str | None = Field(
        default=None, description="覆盖默认 LangGraph Server 地址（调试用）"
    )


__all__ = ["RemoteAgentRequestConfig"]

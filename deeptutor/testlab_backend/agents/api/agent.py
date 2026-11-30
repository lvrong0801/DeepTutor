"""api_agent 的 DSH 图入口。能力与工具绑定由 DSH profile/registry 独立维护。"""
from deeptutor.testlab_backend.agents.api.profile import SYSTEM_PROMPT
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import make_dsh_agent_for

agent = make_agent = make_dsh_agent_for("api_agent")

__all__ = ["agent", "make_agent", "SYSTEM_PROMPT"]

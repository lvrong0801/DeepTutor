"""chat_agent 的 DSH 图入口。能力 profile 不创建模型或旧执行后端。"""
from deeptutor.testlab_backend.agents.chat.profile import SYSTEM_PROMPT, _chat_skills_section
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import make_dsh_agent_for

agent = make_agent = make_dsh_agent_for("chat_agent")

__all__ = ["agent", "make_agent", "SYSTEM_PROMPT", "_chat_skills_section"]

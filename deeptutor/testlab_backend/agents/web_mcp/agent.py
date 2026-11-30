"""web_agent 的 DSH 图入口。导入不会创建模型、浏览器或旧执行后端。"""
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_graph import make_dsh_agent
from deeptutor.testlab_backend.agents.web_mcp.profile import SYSTEM_PROMPT

agent = make_agent = make_dsh_agent

__all__ = ["agent", "make_agent", "SYSTEM_PROMPT"]

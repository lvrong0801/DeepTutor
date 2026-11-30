"""security_agent 的 DSH 图入口。导入不会启动模型、MCP 或旧执行后端。"""
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import make_dsh_agent_for

agent = make_agent = make_dsh_agent_for("security_agent")

__all__ = ["agent", "make_agent"]

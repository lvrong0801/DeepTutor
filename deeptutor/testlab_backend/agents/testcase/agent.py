"""testcase_generator_agent 的 DSH 图入口。工具与技能继承保持独立。"""
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import make_dsh_agent_for

agent = make_agent = make_dsh_agent_for("testcase_generator_agent")

__all__ = ["agent", "make_agent"]

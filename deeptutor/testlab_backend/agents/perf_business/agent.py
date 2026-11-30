"""传统互联网业务性能与全链路诊断 Agent，独立 DSH 能力域。"""
from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import make_dsh_agent_for

agent = make_agent = make_dsh_agent_for("perf_business_agent")

__all__ = ["agent", "make_agent"]

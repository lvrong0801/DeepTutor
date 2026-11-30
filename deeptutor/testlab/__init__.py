"""Testlab — 测试域扩展包（集成 ai-automatic-test-platform）。

把「AI 自动化测试平台」的能力以 Capability（Level 2）+ Tool（Level 1）的
形式接入 DeepTutor 基座。当前实现路线为方案 A（远程适配）：Capability 通过
LangGraph Server 的 REST/SSE 协议远程调用测试平台中已注册的 agent 图，
并把远端事件流翻译成 DeepTutor 的 StreamEvent。

后续演进（方案 B/C）时，本包内的服务层可逐步替换为进程内实现，Capability
对外协议保持不变。
"""

__all__ = ["settings"]

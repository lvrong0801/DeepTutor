"""
Chat Agent Package

资深测试工程师对话智能体：回答任何与软件测试相关的问题。
纯对话形态，无工具调用，直接基于文本模型流式输出。
"""

from deeptutor.testlab_backend.agents.chat.agent import agent

__all__ = ["agent"]

from deeptutor.testlab_backend.agents._shared.messages import append_to_system_message
from langchain.agents.middleware import AgentMiddleware, ModelRequest

from deeptutor.testlab_backend.agents.tools.mcp_plugins import PLATFORM_KB_TOOLS

RAG_SYSTEM_PROMPT_APPENDIX = """

---

# RAG 检索优先策略

当前会话启用了 RAG。若本次 Agent 启动时检测到 `rag_*` 工具可用，必须优先调用 RAG 工具检索历史测试用例、业务规则、接口定义和领域知识。

可用 RAG 工具：
{rag_tools_description}

目标知识库（kb_name）：
{kb_hint}

执行要求：
1. 收到用户需求后，先调用 `rag_kb_query` 或其它可用 `rag_*` 工具检索；
2. 基于 RAG 检索结果做需求分析、测试策略和用例设计；
3. 如果 RAG 返回为空，明确说明「[RAG检索] 未检索到相关历史知识」，再基于用户原始需求继续；
4. RAG 可用时，禁止跳过 RAG 直接生成测试用例。
"""


def get_tool_name(tool) -> str:
    return getattr(tool, "name", "") or ""


def format_rag_tools_description(tools) -> str:
    rag_tools = [tool for tool in tools if get_tool_name(tool).startswith("rag_")]
    if not rag_tools:
        return "- 未检测到可用的 RAG 工具。"
    return "\n".join(
        f"- `{get_tool_name(tool)}`: {getattr(tool, 'description', '') or 'RAG 工具'}"
        for tool in rag_tools
    )


class RAGMiddleware(AgentMiddleware):
    """根据 enable_rag 动态控制 RAG 工具和系统提示词。"""

    def _is_rag_tool(self, tool) -> bool:
        return get_tool_name(tool).startswith("rag_")

    def _inject_rag_prompt(self, request: ModelRequest) -> ModelRequest:
        kb_hint = "默认（平台状态为 ready 的第一个 KB）"
        ctx = (
            getattr(request.runtime, "context", None) if request.runtime else None
        )
        kb_name = getattr(ctx, "kb_name", "") or "" if ctx else ""
        if kb_name:
            kb_hint = f"优先传入 `kb_name=\"{kb_name}\"`；传错名字会先命中别名解析，仍查不到则回退默认。"
        rag_appendix = RAG_SYSTEM_PROMPT_APPENDIX.format(
            rag_tools_description=format_rag_tools_description(request.tools),
            kb_hint=kb_hint,
        )
        new_system_message = append_to_system_message(request.system_message, rag_appendix)
        return request.override(system_message=new_system_message)

    def _filter_rag_tools(self, request: ModelRequest) -> ModelRequest:
        filtered = [tool for tool in request.tools if not self._is_rag_tool(tool)]
        return request.override(tools=filtered)

    def _is_rag_enabled(self, request: ModelRequest) -> bool:
        context = getattr(request.runtime, "context", None) if request.runtime else None
        return getattr(context, "enable_rag", False) if context else False

    def wrap_model_call(self, request, handler):
        if self._is_rag_enabled(request):
            return handler(self._inject_rag_prompt(request))
        return handler(self._filter_rag_tools(request))

    async def awrap_model_call(self, request, handler):
        if self._is_rag_enabled(request):
            return await handler(self._inject_rag_prompt(request))
        return await handler(self._filter_rag_tools(request))

    async def awrap_tool_call(self, request, handler):
        """当 agent 的静态 tools 列表不含 rag_*(未在 create_agent(tools=[]) 显式注册)
        时,ToolNode 不知道这些工具实例,我们在这里把 request.tool 覆盖为平台知识库
        工具实例,让 ToolNode 能真正执行。
        技能、平台和外部 MCP 统一由 DSH runtime 绑定并注入。
        """
        name = request.tool_call.get("name", "")
        if request.tool is None and isinstance(name, str) and name.startswith("rag_"):
            target = next((t for t in PLATFORM_KB_TOOLS["rag"] if t.name == name), None)
            if target is not None:
                return await handler(request.override(tool=target))
        return await handler(request)

    def wrap_tool_call(self, request, handler):
        return handler(request)
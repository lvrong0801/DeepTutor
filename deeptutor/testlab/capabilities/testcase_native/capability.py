"""原生测试用例生成 Capability（Phase C pilot）。

与 testcase_generate 不同：
- 不依赖测试平台 LangGraph Server，agent loop 跑在 DeepTutor 进程内
- 模型直接使用 DeepTutor 前端的模型配置（get_llm_config）
- 挂载 6 个 testlab REST 工具直连 :8002 落库
- 记忆快照、成本（经 UsageTracker/current_usage）、事件协议全程一致

阶段：
- preparing：组装模型与工具，发出护栏提示
- solving：工具增强的 LLM 循环（draft → create → 确认），直到模型收尾
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from deeptutor.agents._shared.capability_result import emit_capability_result
from deeptutor.core.capability_protocol import TurnCapability
from deeptutor.core.context import UnifiedContext
from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.testlab.capabilities.testcase_native.config import (
    TestcaseNativeRequestConfig,
)
from deeptutor.testlab.settings import TestlabSettings
from deeptutor.testlab.tools import (
    TestlabCaseCreateTool,
    TestlabCaseLookupTool,
    TestlabPlanListTool,
    TestlabRunDetailTool,
    TestlabRunListTool,
    TestlabScheduledListTool,
)

logger = logging.getLogger(__name__)

_SYSTEM_ZH = """# 测试用例生成助手（原生模式）

你是一名资深测试工程师，为用户生成并可落库的测试用例。

## 工具
- `testlab_case_create`：创建单条用例（name/module/priority/steps/description/preconditions）——**要完成"生成并入库"的目标就必须调用它**，不要仅描述而不调用。
- `testlab_case_lookup` / `testlab_run_list` / `testlab_run_detail` / `testlab_plan_list` / `testlab_scheduled_list`：查询用。

## 规则
1. 先把需求拆成用例要点（可讨论数量/覆盖点再上工具）。
2. 每条用例调用一次 `testlab_case_create`；最大并行保持 ≤ 5。
3. 优先级未标明时用默认（medium）；名称保持用户前缀约定。
4. 全部完成后，用 1-3 行汇总：已成功创建的编号 + 未创建原因。
5. 用户没要求创建时，只回答设计建议，不调用创建工具。
"""

_SYSTEM_EN = """# Test case generation assistant (native mode)

Blueprints: discuss coverage and case structure first;
use ``testlab_case_create`` once per case to persist into the platform.
Summarize created identifiers at the end. Never claim persistence without calling the tool.
"""


class TestcaseNativeCapability(TurnCapability):
    manifest = builtin_capability_manifest("testcase_native")

    async def run(self, context: UnifiedContext, stream: StreamBus) -> None:
        from deeptutor.services.llm.config import get_llm_config
        from deeptutor.services.llm.exceptions import LLMConfigError

        zh = context.language.startswith("zh")
        requirement = (context.user_message or "").strip()
        if not requirement:
            await stream.error(
                "请先描述要生成的测试用例，例如：为登录页生成 3 条边界异常用例。"
                if zh
                else "Please describe the test cases to generate, e.g.: 3 edge login cases.",
                source=self.name,
                metadata={"code": "requirement_required", "retryable": True},
            )
            return

        settings = TestlabSettings.load()
        cfg = TestcaseNativeRequestConfig.model_validate(context.config_overrides or {})
        try:
            llm = get_llm_config()
        except LLMConfigError as exc:
            await stream.error(
                f"DeepTutor 未配置模型（设置 → 模型配置）: {exc}"
                if zh
                else f"DeepTutor model catalog is empty (Settings → Catalog): {exc}",
                source=self.name,
                metadata={"code": "model_not_configured", "retryable": False},
            )
            return

        # 工具装配（全部本地进程内，不再需要任何外部 agent 框架）
        tools = [
            TestlabCaseLookupTool(),
            TestlabCaseCreateTool(),
            TestlabPlanListTool(),
            TestlabRunListTool(),
            TestlabRunDetailTool(),
            TestlabScheduledListTool(),
        ]
        tool_map = {tool.get_definition().name: tool for tool in tools}
        tool_schemas = [tool.get_definition().to_openai_schema() for tool in tools]

        system_text = (_SYSTEM_ZH if zh else _SYSTEM_EN) + self._memory_suffix(context)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system_text},
            {"role": "user", "content": self._compose_user_message(requirement, settings, cfg)},
        ]
        logger.info("%s: 原生 loop 启动 model=%s base=%s", self.name, llm.model, llm.base_url)

        base_url = (llm.base_url or llm.effective_url or "").strip()
        api_key = (llm.get_api_key() or "").strip()
        temperature = llm.temperature if isinstance(llm.temperature, float) else 0.3
        max_steps = cfg.max_tool_steps

        async with httpx.AsyncClient(trust_env=False, timeout=120.0) as http_client:
            from openai import AsyncOpenAI

            client = AsyncOpenAI(
                base_url=base_url,
                api_key=api_key or None,
                http_client=http_client,
            )

            final_text = ""
            created: list[str] = []
            steps_used = 0
            async with stream.stage("preparing", source=self.name):
                await stream.progress(
                    f"原生模式启动：{len(tools)} 个工具、max_steps={max_steps}"
                    if zh
                    else f"Native mode start: {len(tools)} tools, max_steps={max_steps}",
                    source=self.name,
                    metadata={"tool_count": len(tools)},
                )

            async with stream.stage("solving", source=self.name):
                for step_index in range(1, max_steps + 1):
                    steps_used = step_index
                    response = await client.chat.completions.create(
                        model=llm.model,
                        messages=messages,
                        tools=tool_schemas,
                        temperature=temperature,
                    )
                    choice = response.choices[0]
                    assistant_message = choice.message

                    tool_calls = list(assistant_message.tool_calls or [])
                    if not tool_calls:
                        content = (assistant_message.content or "").strip()
                        if content:
                            final_text = content
                            await stream.content(
                                content, source=self.name, stage="solving"
                            )
                        logger.info("%s: 模型收尾于第 %d 步", self.name, step_index)
                        break

                    # 保留 raw assistant message 维持工具调用上下文
                    messages.append(
                        {
                            "role": "assistant",
                            "content": assistant_message.content or "",
                            "tool_calls": [
                                tc.model_dump() for tc in tool_calls
                            ],
                        }
                    )
                    for tool_call in tool_calls:
                        tool_name = tool_call.function.name or ""
                        args_text = tool_call.function.arguments or "{}"
                        try:
                            args = json.loads(args_text)
                        except ValueError:
                            args = {}
                        await stream.tool_call(
                            tool_name, args, source=self.name, stage="solving"
                        )
                        tool = tool_map.get(tool_name)
                        if tool is None:
                            result_content = f"未知工具 {tool_name}"
                        else:
                            result = await tool.execute(**args)
                            result_content = result.content or ""
                        if tool_name == "testlab_case_create":
                            identifier = (tool and result and (result.metadata.get("case") or {})).get("identifier")
                            if identifier:
                                created.append(identifier)
                        preview = result_content[:400]
                        if len(result_content) > 400:
                            preview = preview.rstrip() + " …"
                        await stream.tool_result(
                            tool_name, preview, source=self.name, stage="solving"
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tool_call.id or "",
                                "name": tool_name,
                                "content": result_content[:2000],
                            }
                        )
                else:
                    final_text = final_text or (
                        f"已达工具步数上限 {max_steps}；循环结束。"
                        if zh
                        else f"Reached max tool steps {max_steps}; loop stopped."
                    )

        summary = ""
        if created:
            summary = (
                ("\n\n" if final_text else "") + "已创建： " + ", ".join(created)
                if zh
                else ("\n\n" if final_text else "") + "Created: " + ", ".join(created)
            )
        payload: dict[str, Any] = {
            "response": (final_text or "") + summary,
            "testlab": {
                "mode": "native",
                "model": llm.model,
                "created": created,
                "steps_used": steps_used,
            },
        }
        await emit_capability_result(stream, payload, source=self.name)

    # ---- 提示词组装 ----
    def _memory_suffix(self, context: UnifiedContext) -> str:
        snapshot = (context.memory_context or "").strip()
        if not snapshot:
            return ""
        return (
            "\n\n---\n\n# DeepTutor 基座长期记忆快照\n"
            "其中关于测试域的偏好与项目约定请优先遵守：\n"
            f"{snapshot}\n"
        )

    def _compose_user_message(
        self,
        requirement: str,
        settings: TestlabSettings,
        cfg: TestcaseNativeRequestConfig,
    ) -> str:
        return (
            f"项目: {settings.project_identifier} 默认目录: {settings.folder_id} "
            f"默认优先级: {cfg.default_priority}\n\n{requirement}"
        )


__all__ = ["TestcaseNativeCapability", "TestcaseNativeRequestConfig"]

"""远程 LangGraph agent 委托 Capability 的通用基类（方案 A 适配层）。

流程（所有测试域一致）：
1. ``delegating`` 阶段：建远程 thread，上报连接进度；
2. 运行阶段：SSE 流式跑远程图，经 ``LangGraphStreamTranslator`` 逐桢转发；
3. 收口：``emit_capability_result`` 输出 response + testlab 元信息。

子类只需声明类属性（assistant id / 配置模型 / 阶段名 / 错误文案），
以及按需覆盖 ``build_remote_context`` 追加单域 context 字段。
"""

from __future__ import annotations

import logging
from typing import Any

from deeptutor.agents._shared.capability_result import emit_capability_result
from deeptutor.core.capability_protocol import TurnCapability
from deeptutor.core.context import UnifiedContext
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.testlab.base_config import RemoteAgentRequestConfig
from deeptutor.testlab.client import LangGraphClient, LangGraphServerError
from deeptutor.testlab.events import LangGraphStreamTranslator
from deeptutor.testlab.settings import TestlabSettings

logger = logging.getLogger(__name__)

_HINT_ZH = (
    "请先在 ai-automatic-test-platform 项目中启动 LangGraph 服务：\n"
    "  python start_server_postgres.py   # 默认监听 :2026\n"
    "或设置环境变量 TESTLAB_LANGGRAPH_BASE_URL 指向实际服务地址。"
)
_HINT_EN = (
    "Start the ai-automatic-test-platform LangGraph server first:\n"
    "  python start_server_postgres.py   # listens on :2026 by default\n"
    "or set TESTLAB_LANGGRAPH_BASE_URL to the correct address."
)


class RemoteLangGraphCapability(TurnCapability):
    """把一次用户 turn 委托给远程测试平台 LangGraph 图的通用 Capability。"""
    # TurnCapability 要求每个子类提供 manifest；基类占位防误实例化
    manifest = None

    # ---- 子类必须覆盖 ----
    #: 远程图在 ai-automatic-test-platform/langgraph.json 中的注册名
    ASSISTANT_ID: str = ""
    #: 单域请求配置模型（RemoteAgentRequestConfig 或其子类）
    CONFIG_MODEL: type[RemoteAgentRequestConfig] = RemoteAgentRequestConfig

    # ---- 子类可选覆盖 ----
    DELEGATE_STAGE = "delegating"
    RUN_STAGE = "running"
    #: 远程 agent context 是否接收 enable_rag 字段
    SUPPORTS_RAG = True

    def empty_requirement_message(self, zh: bool) -> str:
        return (
            "请先描述你要执行的测试任务。"
            if zh
            else "Please describe the testing task to run."
        )

    def no_response_message(self, zh: bool) -> str:
        return (
            "远程执行已完成，但未返回文本；请在测试平台查看产出物。"
            if zh
            else "Remote run finished without a text reply; check the test platform UI."
        )

    def build_remote_context(
        self, cfg: RemoteAgentRequestConfig, settings: TestlabSettings
    ) -> dict[str, Any]:
        """组装远程 agent 的 context；与对端 dataclass 的字段对齐。"""
        remote: dict[str, Any] = {
            "project_identifier": cfg.project_identifier or settings.project_identifier,
            "folder_id": cfg.folder_id or settings.folder_id,
            "current_user_id": settings.user_id,
        }
        if self.SUPPORTS_RAG:
            remote["enable_rag"] = cfg.enable_rag
        return remote

    # ---- 模型配置融合 ----
    def build_llm_configurable(self) -> dict[str, Any] | None:
        """把 DeepTutor 前端配置的模型经 RunnableConfig.configurable 下发。

        远端 RunModelOverrideMiddleware 按 run 消费；DeepTutor 模型目录未
        配置（或配置不全）时返回 None，远端沿用其默认模型，行为向后兼容。
        """
        try:
            from deeptutor.services.llm.config import get_llm_config
            from deeptutor.services.llm.exceptions import LLMConfigError
        except ImportError:  # pragma: no cover - LLM 服务必须存在
            return None
        try:
            cfg = get_llm_config()
        except (LLMConfigError, ValueError) as exc:
            logger.info("testlab 模型下发跳过（DeepTutor 未配置可用模型）: %s", exc)
            return None
        base_url = (cfg.base_url or cfg.effective_url or "").strip()
        api_key = (cfg.get_api_key() or "").strip()
        model = (cfg.model or "").strip()
        if not (base_url and api_key and model):
            return None
        return {
            "llm_model": model,
            "llm_api_base": base_url,
            "llm_api_key": api_key,
        }

    # ---- 记忆融合 ----
    def build_message_content(self, context: UnifiedContext, requirement: str) -> str:
        """把 DeepTutor 长期记忆快照前置于请求（只读注入，不轮询远端）。

        远端 agent 的 AGENTS.md 记忆管作业经验；DeepTutor memory_store 管
        用户稳定偏好与项目约定——两者暂不互相写，以避免双源写丢失，统一
        统一发生在 Phase C。
        """
        snapshot = (context.memory_context or "").strip()
        if not snapshot:
            return requirement
        header = (
            "[DeepTutor 基座长期记忆快照——其中记录的用户稳定偏好与项目约定，回答时优先遵守]\n"
            f"{snapshot}\n"
            "[记忆快照结束]"
        )
        return f"{header}\n\n{requirement}"

    async def run(self, context: UnifiedContext, stream: StreamBus) -> None:
        settings = TestlabSettings.load()
        cfg = self.CONFIG_MODEL.model_validate(context.config_overrides or {})
        zh = context.language.startswith("zh")

        requirement = (context.user_message or "").strip()
        if not requirement:
            await stream.error(
                self.empty_requirement_message(zh),
                source=self.name,
                metadata={"code": "requirement_required", "retryable": True},
            )
            return

        base_url = (cfg.langgraph_base_url or settings.langgraph_base_url).rstrip("/")
        remote_context = self.build_remote_context(cfg, settings)
        turn_id = str(context.metadata.get("turn_id", "") or context.session_id or "")
        thread_metadata = {
            "deeptutor_session": context.session_id or "",
            "deeptutor_turn": turn_id,
            "origin": f"deeptutor/{self.name}",
        }

        client = LangGraphClient(
            base_url,
            connect_timeout=settings.connect_timeout_s,
            request_timeout=settings.request_timeout_s,
        )
        try:
            async with stream.stage(self.DELEGATE_STAGE, source=self.name):
                await stream.progress(
                    f"连接测试平台 LangGraph 服务（{base_url}）…"
                    if zh
                    else f"Connecting to test platform ({base_url})…",
                    source=self.name,
                )
                thread_id = await client.create_thread(metadata=thread_metadata)
                await stream.progress(
                    f"已建立远程会话 thread={thread_id}"
                    if zh
                    else f"Remote thread {thread_id} created",
                    source=self.name,
                    metadata={
                        "thread_id": thread_id,
                        "assistant_id": self.ASSISTANT_ID,
                        "project_identifier": remote_context.get("project_identifier", ""),
                    },
                )

            llm_configurable = self.build_llm_configurable()
            if llm_configurable:
                logger.info(
                    "%s 模型下发: %s via %s",
                    self.name,
                    llm_configurable["llm_model"],
                    llm_configurable["llm_api_base"],
                )
            translator = LangGraphStreamTranslator(
                stream, source=self.name, stage=self.RUN_STAGE
            )
            async with stream.stage(self.RUN_STAGE, source=self.name):
                async for event, data in client.stream_run(
                    thread_id,
                    self.ASSISTANT_ID,
                    input_payload={
                        "messages": [
                            {"role": "user", "content": self.build_message_content(context, requirement)}
                        ]
                    },
                    context=remote_context,
                    metadata=thread_metadata,
                    configurable=llm_configurable,
                ):
                    await translator.handle(event, data)

            payload: dict[str, Any] = {
                "response": translator.assistant_text or self.no_response_message(zh),
                "testlab": {
                    "assistant_id": self.ASSISTANT_ID,
                    "thread_id": thread_id,
                    "base_url": base_url,
                    **{
                        k: v
                        for k, v in remote_context.items()
                        if k != "current_user_id"
                    },
                },
            }
            await emit_capability_result(stream, payload, source=self.name)
        except LangGraphServerError as exc:
            hint = _HINT_ZH if zh else _HINT_EN
            logger.warning("%s 远程调用失败: %s", self.name, exc)
            await stream.error(
                f"测试平台 LangGraph 服务不可用：{exc}\n\n{hint}"
                if zh
                else f"Test platform LangGraph server unavailable: {exc}\n\n{hint}",
                source=self.name,
                metadata={
                    "code": "testlab_unreachable",
                    "retryable": True,
                    "base_url": base_url,
                },
            )
        finally:
            await client.aclose()


__all__ = ["RemoteLangGraphCapability"]

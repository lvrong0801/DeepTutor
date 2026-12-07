"""
大语言模型统一配置中心。

采用具体 SDK 类创建模型，确保可控性和兼容性：
- 文本模型：ChatDeepSeek（深度求索）
- 图片/多模态模型：ChatOpenAI（OpenAI 兼容接口，如豆包、阿里云等）
"""

# type: ignore  MC80OmFIVnBZMlhsa0pYb2phTTZTV1JOTVE9PToyNmU5NWY1NA==

import asyncio
import logging
from functools import lru_cache

from langchain_core.language_models import ModelProfile

from deeptutor.services.llm.openai_http_client import sanitize_invalid_proxy_env
from deeptutor.testlab_backend.config.settings import settings

logger = logging.getLogger(__name__)
# pragma: no cover  MS80OmFIVnBZMlhsa0pYb2phTTZTV1JOTVE9PToyNmU5NWY1NA==


@lru_cache(maxsize=1)
def get_text_model():
    """创建文本处理模型。

    适用于纯文本对话、代码生成、测试用例设计、策略分析等场景。
    优先对接 OpenAI 兼容接口（llm_api_base 非空时，如内部网关的 kimi-k3），
    否则回退到 DeepSeek 官方 API（ChatDeepSeek）。

    Returns:
        配置好 ModelProfile 的聊天模型实例
    """
    # httpx 会把 NO_PROXY 里的 "[::1]" 当 URL 解析并抛 InvalidURL,
    # 导致模型客户端在 Qoder 等终端里根本建不起来。
    sanitize_invalid_proxy_env()
    try:
        if settings.llm_api_base:
            from langchain_openai import ChatOpenAI

            model = ChatOpenAI(
                base_url=settings.llm_api_base,
                api_key=settings.llm_api_key,
                model=settings.llm_model,
                temperature=0.3,
                # new-api 网关偶发 5xx(上游模型抖动):默认 max_retries=2 太快放弃,
                # 长程 web_agent run 跑到 5min+ 才撞上时整个 run 直接 error。
                # 提到 6(指数退避 ~2s/4s/8s/16s/32s/64s),给 transient 502 充分
                # 自愈窗口,同时让可重试错误与不可重试错误的体验差距拉开。
                max_retries=6,
                # 单次 LLM 调用 120s 上限:web_agent 长 snapshot 解析不会 hang 死。
                request_timeout=120,
                # 必须以构造参数注入:实例化后再赋值 model.profile 会让 Pregel streamEvents v2
                # 遍历到未知字段并抛 ShiftError(见 deep_agent_model_langchain.py L252)
                profile=ModelProfile(max_input_tokens=128000),
            )
            logger.info(f"Text model ready: {settings.llm_model} via {settings.llm_api_base}")
            return model

        from langchain_deepseek import ChatDeepSeek

        model = ChatDeepSeek(
            api_key=settings.deepseek_api_key,
            model=settings.llm_model,
            temperature=0.3,
            profile=ModelProfile(max_input_tokens=128000),
        )
        logger.info(f"Text model ready: deepseek/{settings.llm_model}")
        return model
    except Exception as e:
        logger.error(f"Failed to create text model: {e}")
        raise
# pragma: no cover  Mi80OmFIVnBZMlhsa0pYb2phTTZTV1JOTVE9PToyNmU5NWY1NA==


@lru_cache(maxsize=1)
def get_backup_text_model():
    """备用文本模型：主模型走 OpenAI 兼容网关时，以 DeepSeek 官方 API 兜底。

    仅在同时配置了 llm_api_base 与 deepseek_api_key 时可用，否则返回 None。
    供流水线在主模型连续失败（限流/超时/网关故障）后切换使用。
    """
    if not settings.llm_api_base or not settings.deepseek_api_key:
        return None
    sanitize_invalid_proxy_env()
    try:
        from langchain_deepseek import ChatDeepSeek

        model = ChatDeepSeek(
            api_key=settings.deepseek_api_key,
            model="deepseek-chat",
            temperature=0.3,
            profile=ModelProfile(max_input_tokens=64000),
        )
        logger.info("Backup text model ready: deepseek/deepseek-chat")
        return model
    except Exception as e:
        logger.warning(f"Backup text model unavailable: {e}")
        return None


@lru_cache(maxsize=1)
def get_image_model():
    """创建图片处理模型（OpenAI 兼容接口）。

    适用于图片理解、图文混合需求分析、PDF 多模态解析等场景。
    通过 ChatOpenAI 对接任意兼容 OpenAI 接口的视觉模型（如豆包 Vision、通义千问 VL 等）。

    Returns:
        ChatOpenAI 实例
    """
    from langchain_openai import ChatOpenAI
    sanitize_invalid_proxy_env()
    try:
        model = ChatOpenAI(
            base_url=settings.image_parser_api_base,
            api_key=settings.image_parser_api_key,
            model=settings.image_parser_model,
        )
        logger.info(f"Image model ready: {settings.image_parser_model}")
        return model
    except Exception as e:
        logger.error(f"Failed to create image model: {e}")
        raise

# noqa  My80OmFIVnBZMlhsa0pYb2phTTZTV1JOTVE9PToyNmU5NWY1NA==

# 全局模型实例（供各 Agent 直接导入使用）
text_model = get_text_model()
image_model = get_image_model()


def build_text_model(
    *,
    api_base: str,
    api_key: str,
    model_name: str,
    temperature: float = 0.3,
    request_timeout: float = 120,
    max_retries: int = 6,
):
    """按给定参数构建独立文本模型，不修改共享实例。

    通用 agent 沿用 120 秒/6 次重试；同步文档预览应显式传入自己的预算。
    request_timeout 与 max_retries 不传进模型业务 payload；当前 ChatOpenAI 支持
    调用级 timeout，但是重试次数由构造时的 SDK 客户端负责。
    """
    from langchain_openai import ChatOpenAI

    sanitize_invalid_proxy_env()
    return ChatOpenAI(
        base_url=api_base,
        api_key=api_key,
        model=model_name,
        temperature=temperature,
        max_retries=max_retries,
        request_timeout=request_timeout,
        profile=ModelProfile(max_input_tokens=128000),
    )


def is_model_timeout(exc: BaseException) -> bool:
    """识别同步文档链路中的请求超时，不把异常正文透传给用户。"""
    module = type(exc).__module__
    short_name = type(exc).__name__
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return True
    if module.startswith("httpx") and short_name == "TimeoutException":
        return True
    return module.startswith("openai") and short_name in {
        "APITimeoutError", "APIConnectionTimeoutError",
    }


def build_document_text_model():
    """创建文档转 OpenAPI 专用模型，不继承通用长程 agent 的重试预算。"""
    return build_text_model(
        api_base=settings.llm_api_base,
        api_key=settings.llm_api_key,
        model_name=settings.llm_model,
        request_timeout=300,
        max_retries=1,
    )


@lru_cache(maxsize=1)
def get_document_image_model():
    """独立缓存 PDF 视觉识别模型，避免改动通用图片模型客户端。"""
    from langchain_openai import ChatOpenAI

    if not settings.image_parser_api_base:
        raise ValueError("PDF 视觉识别尚未配置 OpenAI 兼容模型接口")

    sanitize_invalid_proxy_env()
    return ChatOpenAI(
        base_url=settings.image_parser_api_base,
        api_key=settings.image_parser_api_key,
        model=settings.image_parser_model,
        request_timeout=180,
        max_retries=1,
    )

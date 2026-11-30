"""裁判（judge）模型 —— DeepEval `DeepEvalBaseLLM` 的 new-api 网关实现。

对接要点：
- 网关 = 现网 new-api（OpenAI 兼容 chat/completions），模型名大小写敏感
- 复用 core/llms 的 sanitize_invalid_proxy_env（trust_env/NO_PROXY 已知坑）
- 超时/重试与 build_text_model 对齐（120s / 6 次指数退避）
- 关键：token 用量持久化到实例属性，供 metric 消费（DeepEval 的
  AnswerRelevancyMetric 等在 measure 后会从 _last_usage 取 token 记成本）

依赖解析特别说明：
- DeepEval 库装在 backend/workspace/deepeval-deps 隔离目录，由
  runner.ensure_quality_eval_deps 在运行时注入 sys.path。
- 本模块**不在 import 时**解析 DeepEvalBaseLLM —— 因为 import 顺序很可能早于 sys.path
  注入，此时 import deepeval 会失败。改为 build_judge_model 调用时才 import。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Optional

logger = logging.getLogger(__name__)


class TokenUsage:
    """与 DeepEval 兼容的最小 token 用量对象。"""

    __slots__ = ("input", "output")

    def __init__(self, input: int = 0, output: int = 0) -> None:  # noqa: A002
        self.input = int(input or 0)
        self.output = int(output or 0)

    def to_dict(self) -> dict[str, int]:
        return {"input": self.input, "output": self.output}


def _resolve_base_llm_class():
    """运行时惰性 import DeepEvalBaseLLM（依赖由 runner.ensure_quality_eval_deps 注入 sys.path）。

    不可用则返回 None，由 NewApiJudgeModel 鸭子类型兜底（不推荐生产用，仅本地兜底）。
    """
    try:
        from deepeval.models.base_model import DeepEvalBaseLLM  # type: ignore
        return DeepEvalBaseLLM
    except Exception:  # noqa: BLE001
        return None


# 模块加载时如果 deps 已经注入则拿到真 base class，否则暂为 None
# —— 真正用在 build_judge_model 时再 resolve class，保证 isinstance OK
_BaseLLM = _resolve_base_llm_class()


# 透传父类：模块加载时 _BaseLLM 可能为 None，此处用 object 兜底；
# build_judge_model 在 sys.path 注入后调用，则会拿到真 DeepEvalBaseLLM
_NewApiJudgeModelBase = _BaseLLM if _BaseLLM is not None else object


class NewApiJudgeModel(_NewApiJudgeModelBase):  # type: ignore[misc]
    """DeepEval judge：new-api 网关 chat/completions 直连。

    继承 DeepEvalBaseLLM（在 deps 注入后），通过 deepeval isinstance 检查；
    deps 未注入时退化为 object 鸭子类型兜底。

    参数：
        model:     裁判模型名（大小写敏感，如 GLM-5.3 / kimi-k3）
        api_base:  new-api base url（http://x:port/v1）
        api_key:   网关 key
        temperature / timeout 与 core/llms.build_text_model 对齐
    """

    def __init__(
        self,
        model: str,
        api_base: str,
        api_key: str,
        *,
        temperature: float = 0.0,
        timeout: float = 120.0,
    ) -> None:
        # DeepEvalBaseLLM 兼容属性：deepeval BaseMetric.__init__ 会读 model.model_name
        self.model_name = model
        self._model_name = model
        self._api_base = api_base
        self._api_key = api_key
        self.temperature = temperature
        self.timeout = timeout
        self._last_usage: Optional[TokenUsage] = None
        self._client = None

    # ---------- DeepEvalBaseLLM 接口 ----------

    def load_model(self):
        """DeepEval 约定：返回底层模型对象（此处为 OpenAI client，惰性构造）。"""
        if self._client is None:
            from openai import OpenAI  # 主 venv 已有，无需走 deps

            from deeptutor.services.llm.openai_http_client import (
                sanitize_invalid_proxy_env,
            )

            sanitize_invalid_proxy_env()
            self._client = OpenAI(
                base_url=self._api_base,
                api_key=self._api_key,
                timeout=self.timeout,
                max_retries=6,
            )
            logger.info("judge OpenAI client ready: model=%s base=%s", self._model_name, self._api_base)
        return self._client

    def generate(self, prompt: str, schema: Any = None) -> Any:
        """同步生成。schema = pydantic BaseModel 时尽量解析为 JSON 对象。"""
        client = self.load_model()
        resp = client.chat.completions.create(
            model=self._model_name,
            messages=[{"role": "user", "content": prompt}],
            temperature=self.temperature,
        )
        self._capture_usage(resp)
        text = (resp.choices[0].message.content or "").strip()
        if schema is None:
            return text
        return self._parse_by_schema(schema, text)

    async def a_generate(self, prompt: str, schema: Any = None) -> Any:
        """异步生成。同步 client 包到 to_thread，避开 httpx 异步在 Windows 沙箱坑。"""
        import asyncio

        return await asyncio.to_thread(self.generate, prompt, schema)

    def get_model_name(self) -> str:
        return self._model_name

    # ---------- 内部帮助 ----------

    def _parse_by_schema(self, schema: Any, text: str) -> Any:
        """按 pydantic schema 解析；多次降级：raw → 脱 markdown ``` → 提取 { ... } 子串。"""
        if hasattr(schema, "model_validate_json"):
            try:
                return schema.model_validate_json(text)
            except Exception:
                pass
        # 脱 markdown 包裹
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL).strip()
        if cleaned != text:
            try:
                return schema.model_validate_json(cleaned)
            except Exception:
                pass
        # 提取第一个 { ... } 块
        try:
            m = re.search(r"\{[\s\S]*\}", text)
            if m:
                data = json.loads(m.group(0))
                return schema.model_validate(data)
        except Exception:
            pass
        # 完全失败：返回原文，让 metric 自己按 text 兜底
        logger.warning(
            "judge 输出未匹配 schema %s; 原文前 200 字: %s",
            getattr(schema, "__name__", schema), text[:200],
        )
        return text

    def _capture_usage(self, resp: Any) -> None:
        usage = getattr(resp, "usage", None) or {}
        prompt_t = getattr(usage, "prompt_tokens", None) or (usage.get("prompt_tokens", 0) if isinstance(usage, dict) else 0)
        completion_t = getattr(usage, "completion_tokens", None) or (usage.get("completion_tokens", 0) if isinstance(usage, dict) else 0)
        self._last_usage = TokenUsage(prompt_t, completion_t)

    def get_last_token_usage(self) -> dict[str, int]:
        """DeepEval BaseMetric 在 measure 结束后会调这个方法（部分版本）取 token 用量。"""
        return (self._last_usage or TokenUsage()).to_dict()


def build_judge_model(settings) -> "NewApiJudgeModel":
    """按 settings 构造 judge；judge_* 未配则回落主 llm_*（new-api 网关）。"""
    api_base = settings.judge_llm_api_base or settings.llm_api_base
    api_key = settings.judge_llm_api_key or settings.llm_api_key
    model = settings.judge_llm_model or settings.llm_model

    if not api_base or not api_key or not model:
        raise RuntimeError(
            "judge 裁判模型未配置完整：judge_llm_api_base/key/model 均未设置时，"
            "需保证主 llm_api_base/llm_api_key/llm_model 已配（new-api 网关）。"
        )

    # 运行时再 resolve 一次 base class：deps 注入后这里能拿到真 DeepEvalBaseLLM
    base = _resolve_base_llm_class()
    if base is not None and NewApiJudgeModel.__bases__[0] is not base:
        # 重新派生一个运行时类，绕过模块加载时 deps 未注入导致的 object 兜底
        NewApiJudgeModelRT = type(
            "NewApiJudgeModel",
            (base,),
            dict(NewApiJudgeModel.__dict__),
        )
        NewApiJudgeModelRT.__module__ = NewApiJudgeModel.__module__
        NewApiJudgeModelRT.__qualname__ = NewApiJudgeModel.__qualname__
        cls = NewApiJudgeModelRT
    else:
        cls = NewApiJudgeModel

    logger.info("DeepEval judge: model=%s base=%s", model, api_base)
    return cls(model=model, api_base=api_base, api_key=api_key)

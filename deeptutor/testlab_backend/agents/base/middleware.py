"""Agent 共享中间件:上下文注入 + 同参数重复调用拦截"""

import asyncio
import hashlib
import json
import logging
from typing import Any, Callable, Iterable, Sequence

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    ModelRetryMiddleware,
)
from langchain_core.messages import ToolMessage

logger = logging.getLogger(__name__)


def build_model_retry_middleware() -> ModelRetryMiddleware:
    """模型调用级重试:补 ChatOpenAI max_retries 够不到的流式中段断帧。

    实案(2026-11-11):new-api 网关转发上游截断的 SSE 帧,httpx 抛
    RemoteProtocolError("malformed chunk footer")——该异常在流式迭代深处抛出,
    不经过 openai SDK 重试层,langchain 的 max_retries=6 也拦不住,
    整个 web_agent run 直接 error、前端"对话已停止"。
    ModelRetryMiddleware.awrap_model_call 包住整个模型节点(含流式消费),
    按官方默认 retry_on(除不可重试 ModelError 外的 Exception 都重试)重试 3 次,
    挫开 1s/2s/4s;全部失败仍以 error 上抛,保持原有失败语义。
    放在各 agent 中间件链尾部(最贴近模型调用,重试只重发模型请求,开销最小)。
    """
    return ModelRetryMiddleware(max_retries=3, on_failure="error")


def build_model_call_limit_middleware(run_limit: int = 80) -> "ModelCallLimitMiddleware":
    """单次 run 模型调用次数上限,到顶优雅收尾而非把线程打成 error。

    实案(2026-11-11):web_agent 长程浏览器探索跑满 150 个 superstep,前端
    只能靠 recursion_limit 硬熔断 → GraphRecursionError → 线程 error、
    用户看到"对话已停止"。150 个 superstep 仅够 49 次模型调用。改为双保险:
    前端 recursion_limit 提到 400(langchain v1 每次模型调用约耗 3~4 个
    superstep,足以撑到 80 次调用),这里用内置 ModelCallLimitMiddleware
    在 80 次模型调用时注入"已达上限"消息并跳 __end__,收尾路径与正常结束
    一致,可继续追问;不要靠 recursion_limit 当主闸。

    放在中间件链首位(最外层),保证所有模型调用都计入。
    """
    from langchain.agents.middleware import ModelCallLimitMiddleware

    return ModelCallLimitMiddleware(run_limit=run_limit, exit_behavior="end")

DEFAULT_CONTEXT_FIELDS: tuple[tuple[str, str], ...] = (
    ("project_identifier", "project_identifier"),
    ("folder_id", "folder_id"),
)


class SanitizeToolPairingMiddleware(AgentMiddleware):
    """模型调用前剔除孤儿 ToolMessage(找不到前置 assistant tool_call 的)。

    实案(2026-11-11):旧执行后端的 summarization 截断历史时会把 assistant 的
    tool_call 消息截掉、却留下对应的 tool 结果消息;Kimi K3 网关严格校验「每条
    tool 消息必须能匹配前置 assistant tool_call」,直接 400
    "tool messages need a resolvable tool name",一条 85 消息、跑了 15 分钟的
    run 当场报废。OpenAI/DeepSeek 对孤儿 tool 消息宽容不代表它有意义,统一在
    模型调用前丢弃。挂在链尾(比 ModelRetryMiddleware 更贴近模型),每次重试
    尝试都会重新清洗。
    """

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        messages = request.messages
        valid_ids: set[str] = set()
        sanitized = []
        dropped = 0
        for message in messages:
            if message.type == "ai":
                for call in getattr(message, "tool_calls", None) or []:
                    call_id = call.get("id") if isinstance(call, dict) else getattr(call, "id", None)
                    if call_id:
                        valid_ids.add(call_id)
                sanitized.append(message)
            elif message.type == "tool":
                if getattr(message, "tool_call_id", None) in valid_ids:
                    sanitized.append(message)
                else:
                    dropped += 1
            else:
                sanitized.append(message)
        if dropped:
            logger.warning("sanitized %d orphan tool messages (no matching tool_call)", dropped)
            request = request.override(messages=sanitized)
        return await handler(request)


class ContextInjectionMiddleware(AgentMiddleware):
    """上下文注入:把运行时 dataclass 字段注入系统提示词。

    fields: (context 属性名, 提示词展示名);extra_notes: 追加在"重要提示"之后的说明行(纯文本)。
    各 agent 需要更复杂的注入文案(如 testcase 的模板类型/RAG 说明+示例)时,覆写 build_context_info。
    """

    def __init__(
        self,
        fields: Sequence[tuple[str, str]] = DEFAULT_CONTEXT_FIELDS,
        extra_notes: Sequence[str] = (),
    ) -> None:
        self._fields = tuple(fields)
        self._extra_notes = tuple(extra_notes)

    def build_context_info(self, ctx: Any) -> str:
        lines = "".join(
            f"\n- `{label}`: `{getattr(ctx, attr, '')}`" for attr, label in self._fields
        )
        notes = "".join(f"\n{note}" for note in self._extra_notes)
        return f"""

---
## 运行时上下文

**当前会话参数(调用工具时必须使用):**{lines}

**重要提示:** 这些参数由系统自动注入,不要询问用户提供。{notes}
---
"""

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        context_info = self.build_context_info(request.runtime.context)
        if isinstance(request.system_message.content, list):
            request.system_message.content = request.system_message.content + [{"type": "text", "text": context_info}]
        else:
            request.system_message.content = request.system_message.content + context_info
        return await handler(request)


class ToolLoopGuardMiddleware(AgentMiddleware):
    """同参数重复工具调用拦截 + 同一执行目标的轮次硬上限。

    事故教训一:模型曾用同一报错参数重试 300+ 次,把线程堆到 670 条消息导致 /state 500、前端卡死。
    事故教训二:模型发现"改个装饰参数就能绕过同参拦截"后,对同一套件连跑十几轮探测,
    烧满 recursion_limit=100 → GraphRecursionError 炸线程、前端无回显。
    因此加 TARGET_TOOLS 硬上限:同一用户轮次内同一执行目标(如某套件的执行)最多 TARGET_MAX 次,
    与提示词"3 轮修复上限"对齐(1 次初跑 + 3 轮修复),超限强制人工介入。
    事故教训三(2026-10-28):execute 沙箱编码 bug 让 stdout 静默丢失,模型换着语法重试同一件事
    30+ 轮(参数各异绕过了同参拦截),烧满 recursion_limit。因此加同结果连败刹车:
    同一轮次内同一工具返回完全相同的结果指纹 ≥ SAME_RESULT_WARN 次时,在结果里追加护栏提示。
    事故教训四(2026-10-28):模型无视参数校验错误与同参拦截文本(save_web_test_script 缺
    script_content 被拦 23 次照打),且拦截路径提前 return、连败刹车统计不到,烧满 100 步。
    因此同参拦截按计数分档:≥ HARD_BLOCK_AT 次升级为「系统强制停止+人工介入格式」硬文案。
    事故教训五(2026-10-30):复合长任务末尾模型在错误路径根下连发 glob,连续 3 次返回空 []
    仍换 pattern 继续磨(status=success 不触发任何护栏),把步数预算烧尽 → GraphRecursionError。
    因此探查类(EMPTY_PROBE_TOOLS)success 但空结果纳入连败:连续 EMPTY_STREAK_WARN 次起在结果里
    追加护栏提示,连续 EMPTY_STREAK_BLOCK 次后直接拦截后续同类调用,逼模型停下找用户确认位置。
    """

    MAX_IDENTICAL = 2
    TARGET_MAX = 4
    # 每轮模型 turn 的非轮询工具调用总数上限:换参绕同参拦截时的兜底
    # (事故链五系列根因都是「不同参数连环试探」烧满 recursion_limit;轮询类工具不计入,
    #  case-gen 的进度轮询本就几十次属正当)
    MAX_CALLS_PER_TURN = 80
    # 同一工具在一轮里被调用的总次数上限 (不同参数也计入) — 治事故教训二 / A/B 对照铁证:
    # lgr Task A 的 browser_navigate 用 ?v=1..?v=N cache buster 换参绕同参拦截 83 次;
    # 同一工具调 30 次已经是「换着参数死磕」的明确信号,继续给参数也不会有新信息。
    # 数值放宽于 MAX_IDENTICAL 但远小于 MAX_CALLS_PER_TURN,让模型在陷深之前被强制收束。
    SAME_TOOL_MAX_PER_TURN = 30
    # 同一域(URL host / file dir / 同 principal)在一轮里被 navigate/click 等探查类工具
    # 触达的次数上限 — 治「同域连环试探」:不同 URL 路径/查询参数但实际是同一页,
    # 模型埋汰在 cache buster 里转不出来。用 host 作为 domain key。
    SAME_DOMAIN_PROBE_MAX = 12
    # 要用 domain 判重的工具:参数里能抽 URL/navigate 类的(host 是判重 key)
    DOMAIN_PROBE_TOOLS: frozenset = frozenset({
        "browser_navigate", "playwright__browser_navigate",
        "browser_click", "playwright__browser_click",
        "browser_type", "playwright__browser_type",
        "browser_evaluate", "playwright__browser_evaluate",
    })
    # 同参连调硬阻断线:普通拦截文案被模型无视时的升级阈值
    HARD_BLOCK_AT = 6
    # 同结果连败刹车:参数换了但结果指纹连续完全相同(典型:底层 bug 导致输出恒为 <no output>),
    # 达到 N 次时往结果里追加护栏提示(不拦截,告知模型换类破法)
    SAME_RESULT_WARN = 4
    # 探查类工具的空结果连败:空结果本身就是答案(目标不存在),连败没有信息量
    EMPTY_PROBE_TOOLS: frozenset = frozenset({"ls", "glob"})
    EMPTY_STREAK_WARN = 2
    EMPTY_STREAK_BLOCK = 3
    TARGET_TOOLS: dict[str, tuple[str, ...]] = {
        "run_webtest_suite": ("web_test_id",),
        "midscene_web_drive": ("url",),
        # 2026-10-30 实案:execute_scenario 被 probe:N 假变量绕同参拦截,编辑-执行循环烧满 150 步
        "execute_scenario": ("scenario_id",),
    }
    # 游标式长轮询工具:相同参数是合法调用(服务端游标推进,结果确实在推进),不受同参拦截
    POLLING_TOOLS: frozenset = frozenset({"get_case_gen_progress"})
    # 读类工具前缀:同参重复≠结果不变(中间可能被 save_* 改写),不适用同参拦截的
    # 「结果不会变化」前提。2026-11-11 实案:模型 save 后回读 attachment 验证被拦死,
    # 读不到新内容只好凭印象反复重写,救脚本长度从 45525 退化成 23747,最终触发
    # summarization 截断 → 孤儿 tool 消息 → K3 网关 400 炸线程。读类同参改为放行+提示。
    READ_TOOL_PREFIXES: tuple[str, ...] = (
        "get_", "list_", "find_", "download_", "read_", "check_", "search_",
    )

    @staticmethod
    def _is_empty_probe_result(result: ToolMessage, content: str) -> bool:
        """success 且内容为空:''、'[]'、'{}'、'null' 或解析后为空 list/dict/None。"""
        if getattr(result, "status", "success") == "error":
            return False
        text = content.strip()
        if not text:
            return True
        if text in ("[]", "{}", "null"):
            return True
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            return False
        return parsed in ([], {}, None, "")

    def __init__(self) -> None:
        self._counts: dict[tuple[str, int, str], int] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def _turn_index(state) -> int:
        # 以用户消息数作为轮次标识:新提问到来后计数自然重置,不误伤"再执行一次"这类正当重复
        messages = (state or {}).get("messages") or []
        n = 0
        for m in messages:
            mtype = m.get("type") if isinstance(m, dict) else getattr(m, "type", None)
            if mtype == "human":
                n += 1
        return n

    async def awrap_tool_call(self, request, handler):
        config = getattr(request.runtime, "config", None) or {}
        thread_id = (config.get("configurable") or {}).get("thread_id", "")
        args_key = json.dumps(
            request.tool_call.get("args") or {},
            sort_keys=True, default=str, ensure_ascii=False,
        )
        key = (thread_id, self._turn_index(request.state), f"{request.tool_call.get('name')}:{args_key}")
        name = request.tool_call.get("name")
        is_polling_tool = name in self.POLLING_TOOLS
        turn_key = (thread_id, self._turn_index(request.state))
        async with self._lock:
            if len(self._counts) > 5000:
                self._counts.clear()
            count = self._counts.get(key, 0) + 1
            self._counts[key] = count
        if is_polling_tool:
            return await handler(request)
        # ---------- 新增: 同工具总次数上限 (不同参数也计入, 治 ?v=N cache-buster 绕行) ---------
        same_tool_key = ("same_tool", thread_id, self._turn_index(request.state), name)
        async with self._lock:
            same_tool_count = self._counts.get(same_tool_key, 0) + 1
            self._counts[same_tool_key] = same_tool_count
        if same_tool_count > self.SAME_TOOL_MAX_PER_TURN:
            logger.warning(
                "同工具本轮调用上限触发: thread=%s tool=%s count=%s",
                thread_id, name, same_tool_count,
            )
            return ToolMessage(
                content=(
                    f"系统硬性拦截:工具 {name} 本轮已被调用 {same_tool_count} 次(含不同参数),"
                    f"超过单工具轮次上限 {self.SAME_TOOL_MAX_PER_TURN}。"
                    "你已经在用「换装饰参数」绕同参拦截了 —— 这是死磕信号,不是推进信号。"
                    "**立即停止再调本工具**,按以下格式如实向用户报告并等待指示:"
                    "1) 现象:你想用本工具完成什么、已尝试过哪几种参数变体、每次结果如何;"
                    "2) 你的根因判断(目标不存在/服务异常/参数语义被误解/缺前置状态);"
                    "3) 已被排除的路径列表;"
                    "4) 可选下一步(让用户挑):换工具/换角度调查、用户介入、或确认任务已完成收敛。"
                ),
                tool_call_id=request.tool_call["id"],
                name=name,
                status="error",
            )
        # ---------- 新增: 同域探查上限 (治同 host 连环 navigate/click) ---------
        if name in self.DOMAIN_PROBE_TOOLS:
            url = (request.tool_call.get("args") or {}).get("url", "")
            if url:
                from urllib.parse import urlparse
                try:
                    host = urlparse(str(url)).netloc.lower() or "unknown"
                except Exception:  # noqa: BLE001
                    host = "unknown"
                dkey = ("same_domain", thread_id, self._turn_index(request.state), name, host)
                async with self._lock:
                    dcount = self._counts.get(dkey, 0) + 1
                    self._counts[dkey] = dcount
                if dcount > self.SAME_DOMAIN_PROBE_MAX:
                    logger.warning(
                        "同域探查上限触发: thread=%s tool=%s host=%s count=%s",
                        thread_id, name, host, dcount,
                    )
                    return ToolMessage(
                        content=(
                            f"系统硬性拦截:工具 {name} 本轮已对域 {host} 调用 {dcount} 次(含不同 URL/参数),"
                            f"超过同域探查上限 {self.SAME_DOMAIN_PROBE_MAX}。"
                            "对同一个域反复 navigate/点击是「埋汰在 cache buster / 路径变体里」的典型症状 —— "
                            "这一页/接口要么不存在、要么不是你的任务入口。"
                            "**立即停止再触达本域**,如实向用户报告:1) 已访问过的 URL 清单;2) 您实际想找到什么;"
                            "3) 您的根因判断;4) 可选下一步。"
                        ),
                        tool_call_id=request.tool_call["id"],
                        name=name,
                        status="error",
                    )
        async with self._lock:
            n_calls_turn = self._counts.get(("turn_calls", *turn_key), 0)
        if n_calls_turn >= self.MAX_CALLS_PER_TURN:
            logger.warning(
                "每轮工具调用预算触发: thread=%s turn=%s tool=%s calls=%s",
                thread_id, turn_key, name, n_calls_turn,
            )
            return ToolMessage(
                content=(
                    f"系统硬性停止:本轮工具调用已达 {self.MAX_CALLS_PER_TURN} 次上限(不计轮询类工具)。"
                    "你不缺信息,缺的是换路:停止继续探测,**立即用已有信息收束**——"
                    "1) 如实列出你目前已经查到的内容与方位;2) 你的受阻判词(选哪条路被卡住);"
                    "3) 可选下一步由用户挑:继续给线索(新参数/新方向),或按「平台缺能力自我完善」直接开发落地。"
                ),
                tool_call_id=request.tool_call["id"],
                name=name,
                status="error",
            )
        async with self._lock:
            self._counts[("turn_calls", *turn_key)] = n_calls_turn + 1
        if name in self.EMPTY_PROBE_TOOLS:
            ekey = (thread_id, self._turn_index(request.state), f"{name}|empty-streak")
            async with self._lock:
                streak_now = self._counts.get(ekey, 0)
            if streak_now >= self.EMPTY_STREAK_BLOCK:
                logger.warning("空结果连败拦截: thread=%s tool=%s streak=%s", thread_id, name, streak_now)
                return ToolMessage(
                    content=(
                        f"已硬性拦截:工具 {name} 本轮已连续 {streak_now} 次返回空结果(不管 pattern 怎么换)。"
                        "空结果本身就是答案——目标文件/目录不在你查找的位置,再换 pattern 也不会变出文件。"
                        "立即停止本工具的后续调用,如实向用户说明:1) 已尝试的路径与 patterns;2) 结论:均未命中;"
                        "3) 请用户确认文件实际位置或给出正确线索,再继续。"
                    ),
                    tool_call_id=request.tool_call["id"],
                    name=name,
                    status="error",
                )
        is_read_tool = bool(name) and name.startswith(self.READ_TOOL_PREFIXES)
        # TARGET_TOOLS(run_webtest_suite/execute_scenario/midscene_web_drive)已有 TARGET_MAX
        # 的「1 初跑 + 3 修复」目标预算兜底,同参拦截对它们是误伤:修复后复跑往往参数完全一样
        # (脚本已改但 web_test_id 没变),被 MAX_IDENTICAL=2 提前拦死比 TARGET_MAX=4 还严,
        # 模型于是往参数里塞装饰字段绕行(事故教训二的来源),或者干脆被锁死无法完成修复闭环。
        # 2026-11-11 实案:补丁后要复跑验证,同参第 3 次被拦,模型被迫 headless=False 绕行。
        # 因此目标预算工具豁免同参拦截,统一交给 TARGET_MAX 管。
        is_target_tool = name in self.TARGET_TOOLS
        if count > self.MAX_IDENTICAL and not is_read_tool and not is_target_tool:
            logger.warning("拦截重复工具调用: thread=%s tool=%s count=%s", thread_id, name, count)
            if count >= self.HARD_BLOCK_AT:
                content = (
                    f"系统强制停止:工具 {name} 本轮已被拦截 {count} 次,模型反复无视错误提示。"
                    "这是硬阻断,不是建议:禁止再以任何参数、任何说法调用本工具实现同一意图。"
                    "立即终止当前尝试,按人工介入格式向用户输出并等待指示:\n"
                    "1) 现象:你想完成什么、每次得到的错误/拦截响应原文\n"
                    "2) 你的根因判断(如:缺必填参数、要查的记录不存在、工具入口与目的不匹配)\n"
                    "3) 已尝试的方案及各次结果\n"
                    "4) 可选下一步,请用户选择或补充信息。"
                )
            else:
                content = (
                    "已拦截:同一工具以完全相同的参数被重复调用,结果不会变化,禁止再次以相同参数调用。"
                    "请:1) 若上次返回错误,**逐字阅读错误文本**并按其提示补全缺失参数,而非原样重发;"
                    "2) 若确实无参数可补,换另一类工具推进;"
                    "3) 若无法推进,停止重试,如实告诉用户当前卡点与原因。"
                    f"(工具 {name},第 {count} 次)"
                )
            return ToolMessage(
                content=content,
                tool_call_id=request.tool_call["id"],
                name=name,
                status="error",
            )

        name = request.tool_call.get("name")
        principal_keys = self.TARGET_TOOLS.get(name)
        if principal_keys:
            args = request.tool_call.get("args") or {}
            principal = tuple(str(args.get(k, "")) for k in principal_keys)
            tkey = (thread_id, self._turn_index(request.state), f"{name}|{'|'.join(principal)}")
            async with self._lock:
                tcount = self._counts.get(tkey, 0) + 1
                self._counts[tkey] = tcount
            if tcount > self.TARGET_MAX:
                logger.warning("达到执行目标轮次上限: thread=%s tool=%s target=%s count=%s",
                               thread_id, name, principal, tcount)
                return ToolMessage(
                    content=(
                        f"已硬性拦截:{name} 对同一目标本轮已执行 {tcount} 次(上限 {self.TARGET_MAX} 次 = 1 次初跑 + 3 轮修复),"
                        "修改任何装饰参数(base_url/headless 等)都不能绕过。立即停止执行流程,按人工介入格式向用户输出并等待指示:\n"
                        "1) 现象:执行了什么、每次的结果与 failure_category\n"
                        "2) 你的根因判断\n"
                        "3) 已尝试的修复及各次结果\n"
                        "4) 可选下一步(如核实探索服务状态/核实凭证/调整断言/更换环境),请用户选择或补充信息。"
                    ),
                    tool_call_id=request.tool_call["id"],
                    name=name,
                    status="error",
                )

        result = await handler(request)
        content = getattr(result, "content", None)
        if isinstance(result, ToolMessage) and isinstance(content, str) and name in self.EMPTY_PROBE_TOOLS:
            ekey = (thread_id, self._turn_index(request.state), f"{name}|empty-streak")
            is_empty = self._is_empty_probe_result(result, content)
            async with self._lock:
                if is_empty:
                    estreak = self._counts.get(ekey, 0) + 1
                    self._counts[ekey] = estreak
                else:
                    self._counts.pop(ekey, None)
                    estreak = 0
            if is_empty and estreak >= self.EMPTY_STREAK_WARN:
                logger.warning("空结果连败提示: thread=%s tool=%s streak=%s", thread_id, name, estreak)
                suffix = (
                    f"\n\n⚠️ 护栏提示:工具 {name} 本轮已连续 {estreak} 次返回空结果(不管 pattern 怎么换)。"
                    "目标文件/目录大概率不在你查找的位置。立即停止换 pattern 重试,向用户说明已查找的位置,"
                    "请用户确认文件实际路径后再继续。"
                )
                if estreak >= self.EMPTY_STREAK_BLOCK:
                    suffix += "(再以此意图调用本工具将被系统拦截)"
                content = content + suffix
                result = result.model_copy(update={"content": content})
        # 读类同参回读:放行后比对上次同参结果——一致则明示「未变化」,断了模型
        # 「再读一次确认」的念头;不一致则沉默放行(read-after-write 是正当读取)。
        # 指纹取全文哈希,前后各一次写入导致的尾部差异也能识别。
        if is_read_tool and isinstance(result, ToolMessage) and isinstance(content, str):
            fp_full = hashlib.sha1(content.strip().encode("utf-8", "replace")).hexdigest()
            fpkey = (thread_id, self._turn_index(request.state), f"readfp|{name}:{args_key}")
            async with self._lock:
                prev_fp = self._counts.get(fpkey)
                self._counts[fpkey] = fp_full  # type: ignore[assignment]
            if prev_fp == fp_full and getattr(result, "status", "success") != "error":
                result = result.model_copy(update={
                    "content": content + (
                        f"\n\n⚠️ 护栏提示:本次读取与上一次以相同参数读取的结果**完全一致**,"
                        f"自上次读取以来该内容未发生变化。无需再次回读确认,请基于已获取的内容继续推进;"
                        f"若你在等某次保存生效,它已体现(或未保存到这个对象,检查保存调用的返回)。"
                    )
                })
        if isinstance(result, ToolMessage) and isinstance(content, str) and not is_read_tool:
            fp = hashlib.sha1(content.strip()[:200].encode("utf-8", "replace")).hexdigest()[:12]
            rkey = (thread_id, self._turn_index(request.state), f"{name}|fp:{fp}")
            async with self._lock:
                streak = self._counts.get(rkey, 0) + 1
                self._counts[rkey] = streak
            if streak >= self.SAME_RESULT_WARN and streak % self.SAME_RESULT_WARN == 0:
                logger.warning("同结果连败刹车: thread=%s tool=%s streak=%s", thread_id, name, streak)
                result = result.model_copy(update={
                    "content": content + (
                        f"\n\n⚠️ 护栏提示:工具 {name} 本轮已连续 {streak} 次返回完全相同的结果(不管参数怎么换)。"
                        "继续以同一意图换语法/换路径重试不会产生新信息,立即停下:改用不同类别的工具推进;"
                        "若属于底层故障(如命令输出异常为空),相信结果、如实向用户报告卡点,不要再探测。"
                    )
                })
        return result


class ToolErrorCatchMiddleware(AgentMiddleware):
    """工具异常兜底:任何工具(含 旧原生文件工具、task 子代理)抛异常时
    转为 error ToolMessage 让模型自愈,而不是穿透 tools 节点炸掉整条 run。

    事故教训:web_agent 子代理把绝对 Windows 路径(指向 workspace/webtest,在 FS root 之外)
    传给 read_file,FilesystemBackend 抛 ValueError 穿透,线程 status=error 且无任何对话回显。
    """

    async def awrap_tool_call(self, request, handler):
        name = request.tool_call.get("name")
        try:
            return await handler(request)
        except Exception as e:  # noqa: BLE001
            logger.warning("工具异常已兜底: tool=%s %s: %s", name, type(e).__name__, e)
            return ToolMessage(
                content=(
                    f"工具 {name} 执行出错({type(e).__name__}): {e}\n"
                    "请根据错误修正调用方式后重试:文件操作必须使用根目录内的相对虚拟路径(如 /spec/...),"
                    "不要传绝对路径;子代理/其他工具出错则按其错误语义修正参数或改用其他工具。"
                    "若多次修正仍失败,停止重试,如实向用户说明卡点。"
                ),
                tool_call_id=request.tool_call["id"],
                name=name,
                status="error",
            )


class RunModelOverrideMiddleware(AgentMiddleware):
    """按次运行覆盖 LLM 模型的中间件（融合 DeepTutor 基座前端的模型配置）。

    外部宿主在启动一次 run 时把模型配置写进 RunnableConfig["configurable"]：
    ``llm_model`` / ``llm_api_base`` / ``llm_api_key`` 三者齐全才生效；
    缺失任一字段则完全沿用平台现有默认模型（settings/.env），与存量调用兼容。
    这样用户在 DeepTutor 前端配置页改模型，测试域 agent 下一次 run 立即生效。
    """

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        override = resolve_run_model(request.runtime.context)
        if override is not None:
            request = request.override(model=override)
        return await handler(request)


def resolve_run_model(runtime_ctx: Any):
    """三源回退解析 per-run 模型覆盖；齐全则返回新模型实例，否则 None。

    供当前执行后端的模型覆盖组件与历史消息处理这类
    手写 node 图共用。字段语义见 RunModelOverrideMiddleware docstring。
    """
    run_config: dict = {}
    try:
        from langgraph.config import get_config

        run_config = get_config()
    except RuntimeError:
        # 非 runnable 上下文（单测/直接调用）：不覆盖
        run_config = {}
    sources: list[dict] = [
        {k: getattr(runtime_ctx, k, None) for k in ("llm_model", "llm_api_base", "llm_api_key")},
        run_config.get("metadata") or {},
        run_config.get("configurable") or {},
    ]

    def _pick(key: str) -> str:
        for source in sources:
            value = source.get(key) if isinstance(source, dict) else None
            if value:
                return str(value).strip()
        return ""

    model_name = _pick("llm_model")
    api_base = _pick("llm_api_base")
    api_key = _pick("llm_api_key")
    if model_name and api_base and api_key:
        from deeptutor.testlab_backend.core.llms import build_text_model

        logger.warning("🔄 RunModelOverride: 模型按 run 覆盖为 %s via %s", model_name, api_base)
        return build_text_model(api_base=api_base, api_key=api_key, model_name=model_name)
    return None

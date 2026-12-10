"""
AI 用例设计流水线

进程内任务管理器 + LLM 生成流水线:
- analyze        调研 → 场景建模 → 提取测试点
- generate       由已通过的测试点生成用例
- expert_review  对待评审测试点给出专家建议

事件统一持久化为 TCTaskEvent 并扇出给 SSE 订阅者,
事件协议与参考站点对齐(task_id/stage_start/stage_end/
scenario_map/test_point/case/analysis_summary/batch_summary/
expert_review_*/progress/cancelled/complete/error)。
"""

import asyncio
import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from deeptutor.testlab_backend.config.database import async_session_factory
from deeptutor.testlab_backend.utils.case_excel import case_type_label
from deeptutor.testlab_backend.services.objective_scope import build_scope
from deeptutor.testlab_backend.services.quality_eval.deterministic import (
    evaluate_pipeline_case,
)
from deeptutor.testlab_backend.models.testcase_gen import (
    TCAnalysisBatch,
    TCLibraryCase,
    TCScenario,
    TCTask,
    TCTaskEvent,
    TCTestPoint,
)

logger = logging.getLogger(__name__)

CASE_TYPES = [
    "functional", "ui", "boundary", "exception", "realtime", "permission",
    "security", "api", "performance", "scenario",
]
TEST_CATEGORIES = ["functional", "ui", "api", "performance", "security"]
PRIORITIES = ["P0", "P1", "P2", "P3"]

_CASE_NO_RE = re.compile(r"^TC-([A-Z]{2,4})-(\d{3,})$")
_MODULE_ABBR_RE = re.compile(r"^[A-Z]{2,4}$")
DESIGN_METHODS = ["等价类", "边界值", "场景法", "判定表", "错误推测", "状态迁移"]

TERMINAL_EVENTS = {"complete", "error", "cancelled"}
# 送进模型的预算:单来源/总量。解析层已不再轻易截断(上限 20 万字),
# 这里的预算才是"模型实际看到多少"的唯一真相,超出时按相关度选段并如实回报。
MAX_SOURCE_CHARS = 32000
PER_SOURCE_CHARS = 16000
SOURCE_CHUNK_CHARS = 1200
SCENARIO_CORPUS_CHARS = 24000
LLM_MAX_ATTEMPTS = 3
LLM_CONCURRENCY = 4

# 需求文档里"决定测试点"的措辞:命中越多,越值得占用上下文预算
_REQUIREMENT_HINTS = (
    "必须", "不得", "禁止", "应当", "需要", "支持", "验收", "异常", "失败", "超时",
    "边界", "上限", "下限", "权限", "角色", "状态", "字段", "校验", "格式", "默认",
    "并发", "重试", "幂等", "回调", "限额", "过期", "兼容", "流程", "规则",
)


def _split_source_chunks(text: str, size: int = SOURCE_CHUNK_CHARS) -> list[str]:
    """按空行段落切块,单块控制在 size 左右;超长段落硬切,保证不丢内容。"""
    paragraphs = [part for part in re.split(r"\n\s*\n", text) if part.strip()]
    chunks: list[str] = []
    buffer = ""
    for paragraph in paragraphs:
        while len(paragraph) > size:
            if buffer:
                chunks.append(buffer)
                buffer = ""
            chunks.append(paragraph[:size])
            paragraph = paragraph[size:]
        if not paragraph:
            continue
        candidate = f"{buffer}\n\n{paragraph}" if buffer else paragraph
        if len(candidate) <= size:
            buffer = candidate
        else:
            if buffer:
                chunks.append(buffer)
            buffer = paragraph
    if buffer:
        chunks.append(buffer)
    return chunks or [text]


def _objective_tokens(objective: str) -> list[str]:
    tokens = [t for t in re.split(r"[^\w]+", objective or "") if len(t) >= 2]
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", objective or ""):
        tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return list(dict.fromkeys(tokens))


def _chunk_score(chunk: str, tokens: list[str]) -> int:
    score = sum(chunk.count(token) * len(token) for token in tokens)
    score += sum(chunk.count(hint) * 2 for hint in _REQUIREMENT_HINTS)
    if chunk.lstrip().startswith("#"):
        score += 3  # 小标题段通常定义了一个功能域
    return score


def _select_relevant_chunks(text: str, budget: int, objective: str) -> tuple[str, int, int]:
    """超预算时按与测试目标的相关度选段(保持原文顺序),返回 (文本, 选用块数, 总块数)。

    选出的内容仍是原文片段,所以下游 source_quotes 的原文校验不会被绕过。
    """
    chunks = _split_source_chunks(text)
    if len(chunks) <= 1 or len(text) <= budget:
        return text[:budget], len(chunks), len(chunks)
    tokens = _objective_tokens(objective)
    ranked = sorted(
        range(len(chunks)),
        key=lambda index: (-_chunk_score(chunks[index], tokens), index),
    )
    chosen: list[int] = []
    used = 0
    for index in ranked:
        length = len(chunks[index]) + 2
        if used + length > budget:
            continue
        chosen.append(index)
        used += length
    if not chosen:  # 预算小于单块时至少给第一块
        return chunks[0][:budget], 1, len(chunks)
    chosen.sort()
    return "\n\n".join(chunks[index] for index in chosen), len(chosen), len(chunks)


def _assemble_corpus(sources: list[dict], objective: str = "") -> tuple[str, list[str]]:
    """拼接来源文本;返回 (corpus, source_notes)。

    单来源超预算时不再"砍掉尾部",而是按与测试目标的相关度选段,
    并在 notes 里说明原文多少字、选送了多少段,让用户看得见覆盖范围。
    """
    chunks: list[str] = []
    notes: list[str] = []
    total = 0
    for src in sources or []:
        kind = str(src.get("kind") or "")
        payload = src.get("payload")
        label = {"chat_notes": "对话补充说明"}.get(kind, kind or "source")
        text = ""
        if isinstance(payload, str):
            text = payload
        elif isinstance(payload, dict):
            if isinstance(payload.get("text"), str):
                text = payload["text"]
            label = str(payload.get("name") or payload.get("source") or label)
        if kind == "web_page":
            label = f"网页:{label}" if not label.startswith("网页") else label
        if text:
            remaining = MAX_SOURCE_CHARS - total
            if remaining <= 0:
                notes.append(f"已跳过来源:{label}(超出素材总预算 {MAX_SOURCE_CHARS} 字)")
                continue
            budget = min(PER_SOURCE_CHARS, remaining)
            original_chars = len(text)
            selected, kept, total_chunks = _select_relevant_chunks(text, budget, objective)
            total += len(selected)
            chunks.append(f"【来源:{label}】\n{selected}")
            if selected != text and kept < total_chunks:
                notes.append(
                    f"已读取来源:{label}(原文 {original_chars} 字,"
                    f"按与测试目标的相关度选送 {kept}/{total_chunks} 段共 {len(selected)} 字)"
                )
            elif len(selected) < original_chars:
                notes.append(
                    f"已读取来源:{label}(原文 {original_chars} 字,受预算限制送入 {len(selected)} 字)"
                )
            else:
                notes.append(f"已读取来源:{label}(全文 {original_chars} 字)")
        elif kind == "knowledge_base":
            notes.append("已启用知识库检索(RAG)")
        elif kind == "attachment":
            name = (payload or {}).get("name", "附件") if isinstance(payload, dict) else "附件"
            notes.append(f"已收到附件:{name}")
    return "\n\n".join(chunks), notes



# ---------- LLM 输出 schema(凡能确定性校验的结构,不留给提示词祈祷) ----------


class _SourceQuoteOut(BaseModel):
    source: str = "素材"
    quote: str = Field(min_length=1)


class _ScenarioOut(BaseModel):
    name: str = Field(min_length=1)
    module: str | None = None
    flow_kind: Literal["main", "exception"] = "main"
    actors: list[str] = Field(default_factory=list)
    point_budget: int = Field(
        default=3, ge=1, le=8,
        description="该场景建议提取的测试点数量,按功能复杂度与风险定:简单 1-2,常规 3-4,复杂/高风险 5-6",
    )


class _ScenarioList(BaseModel):
    scenarios: list[_ScenarioOut] = Field(min_length=1)


class _PointOut(BaseModel):
    title: str = Field(min_length=1)
    intent: str | None = None
    module: str | None = None
    test_category: Literal["functional", "ui", "api", "performance", "security"] = "functional"
    priority_suggested: Literal["P0", "P1", "P2", "P3"] = "P2"
    design_methods: list[str] = Field(default_factory=list)
    source_quotes: list[_SourceQuoteOut] = Field(default_factory=list)


class _PointList(BaseModel):
    points: list[_PointOut] = Field(min_length=1)


class _CaseStepOut(BaseModel):
    action: str = Field(min_length=1)
    expected: str = Field(min_length=1)


class _CaseOut(BaseModel):
    title: str = Field(min_length=1, description="测试目的")
    module: str | None = None
    module_abbr: str | None = Field(
        default=None, description="模块缩写,2-4 位大写字母,用于拼用例编号",
    )
    sub_module: str | None = None
    feature_point: str | None = None
    case_type: Literal[
        "functional", "ui", "boundary", "exception", "realtime", "permission",
        "security", "api", "performance", "scenario",
    ] = "functional"
    test_category: Literal["functional", "ui", "api", "performance", "security"] = "functional"
    priority: Literal["P0", "P1", "P2", "P3"] = "P2"
    preconditions: str | None = None
    steps: list[_CaseStepOut] = Field(min_length=2, max_length=10)
    expected_result: str | None = None
    test_data: str | None = None
    related_interface: str | None = None
    remarks: str | None = None
    design_methods: list[str] = Field(default_factory=list)


class _CaseList(BaseModel):
    cases: list[_CaseOut] = Field(min_length=1)


class _VerdictOut(BaseModel):
    verdict: Literal["approve", "reject", "uncertain"]
    comment: str = ""


def _extract_json(text: str) -> Any:
    """从 LLM 回复中提取 JSON(容忍 markdown 代码块与前后多余文本)"""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(.+?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"[\{\[].*[\}\]]", text, re.DOTALL)
        if match:
            return json.loads(match.group(0))
        raise


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(c.get("text", "") for c in content if isinstance(c, dict))


async def _llm_json(prompt: str, schema: type[BaseModel] | None = None) -> Any:
    """LLM 调用 -> JSON 提取 -> (可选)Pydantic 校验。

    解析/校验失败时把错误详情回灌给模型重试(受控生成);
    网络/限流等瞬时错误原样退避重试;全部耗尽后若配置了备用模型则切换兜底。
    """
    from langchain_core.messages import HumanMessage

    from deeptutor.testlab_backend.core.llms import text_model

    last_error: Exception | None = None
    feedback = ""
    for attempt in range(LLM_MAX_ATTEMPTS):
        try:
            resp = await text_model.ainvoke([HumanMessage(content=prompt + feedback)])
            content = _content_to_text(resp.content)
        except Exception as exc:  # 瞬时错误:退避后原样重试
            last_error = exc
            logger.warning("llm call attempt %d failed: %s", attempt + 1, exc)
            await asyncio.sleep(min(2 ** attempt, 4))
            continue
        try:
            data = _extract_json(content)
            return schema.model_validate(data) if schema is not None else data
        except Exception as exc:  # 解析/校验错误:回灌错误详情让模型自纠
            last_error = exc
            logger.warning("llm output attempt %d invalid: %s", attempt + 1, exc)
            feedback = (
                f"\n\n上次输出未通过校验:{str(exc)[:600]}\n"
                "请修正后重新输出,仅返回合法 JSON,不要包含其他内容。"
            )
    from deeptutor.testlab_backend.core.llms import get_backup_text_model

    backup = get_backup_text_model()
    if backup is not None:
        try:
            resp = await backup.ainvoke([HumanMessage(content=prompt)])
            data = _extract_json(_content_to_text(resp.content))
            return schema.model_validate(data) if schema is not None else data
        except Exception as exc:
            logger.warning("llm backup model failed: %s", exc)
    raise ValueError(f"LLM 多次调用/校验失败: {last_error}")


_QUOTE_WS = re.compile(r"\s+")


def _verify_source_quotes(quotes: list[dict], corpus: str) -> list[dict]:
    """防伪:丢弃无法匹配素材原文的引用,堵住模型编造需求的口子。

    无原文可引时( corpus 为空)全部保留,视为基于经验的推断。
    长引用以前 60 字做归一化包含匹配,容忍 PDF 换行/空白差异。
    """
    if not quotes or not corpus.strip():
        return quotes
    haystack = _QUOTE_WS.sub("", corpus)
    keep: list[dict] = []
    dropped = 0
    for q in quotes:
        needle = _QUOTE_WS.sub("", str(q.get("quote") or ""))
        probe = needle[:60]
        if probe and probe in haystack:
            keep.append(q)
        else:
            dropped += 1
    if dropped:
        logger.info("source_quotes 防伪校验:丢弃 %d 条非原文引用", dropped)
    return keep


async def _gather_bounded(
    coros: list, *, propagate: tuple[type[BaseException], ...] = (),
) -> list:
    """有界并发执行，普通单项失败降级；明确的宿主失效必须传播。"""
    sem = asyncio.Semaphore(LLM_CONCURRENCY)

    async def _run(coro):
        async with sem:
            try:
                return await coro
            except propagate:
                raise
            except Exception as exc:
                logger.warning("bounded task failed: %s", exc)
                return None

    return await asyncio.gather(*[_run(c) for c in coros])


class _RuntimeEntry:
    __slots__ = ("runner", "subscribers", "seq")

    def __init__(self) -> None:
        self.runner: asyncio.Task | None = None
        self.subscribers: list[asyncio.Queue] = []
        self.seq = 0


class TaskManager:
    """进程内任务注册表(单 worker 开发部署假设)"""

    def __init__(self) -> None:
        self._entries: dict[UUID, _RuntimeEntry] = {}

    def _entry(self, task_id: UUID) -> _RuntimeEntry:
        return self._entries.setdefault(task_id, _RuntimeEntry())

    def has_runner(self, task_id: UUID) -> bool:
        entry = self._entries.get(task_id)
        return bool(entry and entry.runner and not entry.runner.done())

    def subscribe(self, task_id: UUID) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self._entry(task_id).subscribers.append(queue)
        return queue

    def unsubscribe(self, task_id: UUID, queue: asyncio.Queue) -> None:
        entry = self._entries.get(task_id)
        if entry and queue in entry.subscribers:
            entry.subscribers.remove(queue)

    async def emit(self, task_id: UUID, event_type: str, data: dict[str, Any]) -> int:
        """持久化事件并扇出(先落库再推送,SSE 重放不丢不重)"""
        entry = self._entry(task_id)
        entry.seq += 1
        seq = entry.seq

        async with async_session_factory() as session:
            session.add(TCTaskEvent(task_id=task_id, seq=seq, type=event_type, data=data))
            await session.commit()

        frame = {"seq": seq, "type": event_type, **data}
        for queue in list(entry.subscribers):
            queue.put_nowait((seq, frame))
        return seq

    def start(self, task_id: UUID, coro) -> None:
        entry = self._entry(task_id)
        entry.runner = asyncio.create_task(coro)

    async def cancel(self, task_id: UUID) -> bool:
        entry = self._entries.get(task_id)
        if entry and entry.runner and not entry.runner.done():
            entry.runner.cancel()
            return True
        return False

    def reset(self, task_id: UUID) -> None:
        entry = self._entries.get(task_id)
        if entry:
            entry.seq = 0
            entry.runner = None


task_manager = TaskManager()



async def _retrieve_kb_context(query: str, workspace: str | None = None) -> str:
    """经平台内置知识库检索;未登记/未绑定/无结果时返回空串(降级不阻塞任务)。

    平台知识库由 `get_bound_mcp_tools("testcase_generator_agent")` 在
    slug=rag 绑定时注入(工具名 rag_kb_query,前缀与平台绑定约定一致)。
    """
    query = (query or "").strip() or "通用业务背景知识"
    try:
        from deeptutor.testlab_backend.agents.tools.mcp_plugins import get_bound_mcp_tools

        tools, _ = await get_bound_mcp_tools("testcase_generator_agent")
        rag_tool = next(
            (t for t in tools if getattr(t, "name", "") == "rag_kb_query"), None
        )
        if rag_tool is None:
            logger.info("平台知识库检索工具未注入(slug=rag 未绑定),跳过")
            return ""
        args: dict[str, Any] = {"query": query}
        if workspace:
            args["kb_name"] = workspace
        result = await rag_tool.ainvoke(args)
        if isinstance(result, list):
            result = "".join(
                block.get("text", "") for block in result if isinstance(block, dict)
            ).strip()
        if isinstance(result, dict):
            if result.get("error"):
                logger.info("知识库检索失败: %s", result.get("error"))
                return ""
            return str(result.get("answer") or result.get("context") or "")
        if isinstance(result, str):
            try:
                parsed = json.loads(result)
                if isinstance(parsed, dict):
                    if parsed.get("error"):
                        return ""
                    return str(parsed.get("answer") or parsed.get("context") or "")
            except (ValueError, TypeError):
                return result
    except Exception as e:
        logger.warning("知识库检索异常,已跳过: %s", e)
    return ""


def _priority_hint(bias: str) -> str:
    if bias in PRIORITIES:
        return f"优先级整体偏向 {bias}(可上下浮动一档)。"
    return "按风险自动分配优先级(P0 最高,P3 最低)。"


# 前端勾选的类型键 → (大类, 子类型),用于把提示词里的英文键翻成表格里的组合值
_TYPE_TO_PAIR = {
    "functional": ("functional", "functional"),
    "ui": ("functional", "ui"),
    "boundary": ("functional", "boundary"),
    "exception": ("functional", "exception"),
    "realtime": ("functional", "realtime"),
    "permission": ("functional", "permission"),
    "security": ("functional", "security"),
    "api": ("api", "functional"),
    "performance": ("performance", "functional"),
    "scenario": ("functional", "functional"),
}


def _type_display(value: str) -> str:
    category, subtype = _TYPE_TO_PAIR.get(value, ("functional", "functional"))
    return case_type_label(category, subtype)


def _types_hint(case_types: list[str], per_type_counts: dict | None) -> str:
    if per_type_counts:
        parts = [
            f"{_type_display(k)}={v}个" for k, v in per_type_counts.items()
            if isinstance(v, int) and v > 0
        ]
        if parts:
            return "各类型目标数量:" + ",".join(parts)
    if case_types:
        return "用例类型需覆盖:" + ",".join(_type_display(t) for t in case_types)
    return "用例类型不限(功能为主,兼顾边界与异常)。"


def _fallback_module_abbr(module: str) -> str:
    """模块名兜底缩写:有英文取英文字母;纯中文时用 MOD+稳定哈希位,保证同模块恒定。"""
    letters = re.sub(r"[^A-Za-z]", "", module or "").upper()
    if len(letters) >= 2:
        return letters[:4]
    digest = hashlib.md5((module or "").encode("utf-8")).hexdigest()
    return f"MOD{digest[0].upper()}"


async def _load_case_no_state(session, project_id) -> tuple[dict[str, str], dict[str, int]]:
    """回收项目既有用例编号,得到 (模块→缩写, 模块→已用最大序号)。

    保证同一模块的缩写稳定、序号接续,不因重新生成而撞号或换缩写。
    """
    rows = (await session.execute(
        select(TCLibraryCase.module, TCLibraryCase.case_no).where(
            TCLibraryCase.project_id == project_id,
            TCLibraryCase.module.isnot(None),
            TCLibraryCase.case_no.isnot(None),
        )
    )).all()
    abbrs: dict[str, str] = {}
    seqs: dict[str, int] = {}
    for module, case_no in rows:
        match = _CASE_NO_RE.match((case_no or "").strip())
        if not match:
            continue
        name = (module or "").strip()
        if not name:
            continue
        abbrs.setdefault(name, match.group(1))
        seqs[name] = max(seqs.get(name, 0), int(match.group(2)))
    return abbrs, seqs


def _next_case_no(
    module: str,
    requested_abbr: str | None,
    abbrs: dict[str, str],
    seqs: dict[str, int],
) -> str:
    """生成 TC-模块缩写-三位序号,同模块缩写沿用、序号递增。"""
    name = (module or "").strip() or "通用"
    abbr = abbrs.get(name)
    if not abbr:
        candidate = (requested_abbr or "").strip().upper()
        abbr = candidate if _MODULE_ABBR_RE.match(candidate) else _fallback_module_abbr(name)
        abbrs[name] = abbr
    seqs[name] = seqs.get(name, 0) + 1
    return f"TC-{abbr}-{seqs[name]:03d}"


async def _load_style_exemplars(session, project_id) -> tuple[str, int]:
    """评审飞轮:取本项目最近被人工采纳的用例作为风格范例,返回 (prompt 片段, 条数)。

    只取本项目样本,避免跨项目风格/数据泄漏。
    """
    rows = (await session.execute(
        select(TCLibraryCase)
        .where(TCLibraryCase.project_id == project_id, TCLibraryCase.status == "adopted")
        .order_by(TCLibraryCase.updated_at.desc())
        .limit(3)
    )).scalars().all()
    if not rows:
        return "", 0
    lines: list[str] = []
    for i, c in enumerate(rows, 1):
        steps = c.steps if isinstance(c.steps, list) else []
        step_txt = " / ".join(
            f"{s.get('action', '')}→{s.get('expected', '')}"
            for s in steps[:4]
            if isinstance(s, dict)
        )
        lines.append(
            f"{i}. 标题:{c.title} | 优先级:{c.priority} | 前置:{c.preconditions or '无'}"
            f" | 步骤:{step_txt} | 整体预期:{c.expected_result or '无'}"
        )
    block = (
        "\n以下是本项目中已通过人工评审采纳的用例范例,请对齐其详略程度与表述风格"
        "(仅参考风格,严禁照抄内容,测试目标与测试点以上文为准):\n" + "\n".join(lines) + "\n"
    )
    return block[:1500], len(rows)


# 项目根目录(backend/app/services/testcase_pipeline.py -> 上溯三级)
_PROJECT_ROOT = Path(__file__).resolve().parents[3]

# 各流水线阶段加载的方法论 Skill(testcase SKILL.md 全文注入提示词)
_PHASE_SKILLS: dict[str, tuple[str, ...]] = {
    "analyze": ("requirement-analysis", "test-strategy"),
    "extract_points": ("requirement-analysis",),
    "generate": ("test-case-design", "case-template", "test-data-generator"),
    "expert_review": ("case-template", "quality-review"),
}


def _load_skills(*names: str) -> tuple[str, list[str]]:
    """按名读取 testcase skills 的 SKILL.md 全文,拼为方法论约束块。

    查找顺序:测试平台自身 skills 根 → 基座个性化技能库(skill_bridge),
    两边都可用,个性化里装的技能无需重复配置。
    每次任务运行时重新读文件(不缓存),保证用户修改 skill 后立即生效;
    文件缺失时跳过并只记录日志,不影响主流程。
    """
    from deeptutor.testlab_backend.services.skill_bridge import find_skill_text

    parts: list[str] = []
    loaded: list[str] = []
    for name in names:
        text = find_skill_text("testcase", name)
        if not text:
            continue
        parts.append(f"### Skill「{name}」全文\n{text}")
        loaded.append(name)
    if not parts:
        return "", []
    block = (
        "\n\n# 强制方法论规范(以下规范为资深测试团队沉淀的正式工作标准,本次任务必须逐条遵循)"
        + "\n\n".join(parts)
        + "\n\n# 规范执行要求:产出内容必须体现上述规范的方法与红线;与规范冲突时以规范为准。\n"
    )
    return block, loaded


async def _run_analyze_pipeline(task_id: UUID, task: TCTask, payload: dict) -> None:
    objective = (payload.get("objective") or "").strip()
    sources = payload.get("sources") or []
    count = int(payload.get("count") or 0)
    case_types = [t for t in (payload.get("case_types") or []) if t in CASE_TYPES]
    priority = str(payload.get("priority") or "")

    await task_manager.emit(task_id, "stage_start", {"stage": "调研"})
    corpus, notes = _assemble_corpus(sources, objective)
    for note in notes:
        await task_manager.emit(task_id, "progress", {"content": note})
    kb_sources = [s for s in sources if str(s.get("kind") or "") == "knowledge_base"]
    if kb_sources:
        kb_payload = kb_sources[0].get("payload")
        workspace = (
            kb_payload
            if isinstance(kb_payload, str) and kb_payload not in ("", "rag")
            else None
        )
        kb_text = await _retrieve_kb_context(objective, workspace)
        if kb_text:
            chunk = kb_text[:PER_SOURCE_CHARS]
            kb_chunk = f"【来源:知识库(RAG检索,仅作背景参考,不得改变测试目标)】\n{chunk}"
            corpus = f"{corpus}\n\n{kb_chunk}" if corpus else kb_chunk
            await task_manager.emit(
                task_id, "progress", {"content": f"已完成知识库检索:{len(chunk)} 字"}
            )
        else:
            await task_manager.emit(
                task_id, "progress", {"content": "知识库检索无结果或服务不可用,已跳过"}
            )
    source_events = [{"type": s.get("kind"), "label": (s.get("payload") if isinstance(s.get("payload"), str) else (s.get("payload") or {}).get("name", "")) or s.get("kind"), "count": 1, "pages": []} for s in sources]
    if source_events:
        await task_manager.emit(task_id, "sources", {"sources": source_events})
    if not corpus and not objective:
        raise ValueError("请填写测试目标或提供生成素材")
    web_hint = (
        "\n网页类来源说明:标记为「网页:」的素材包含【页面大纲】【正文内容】与【交互元素清单】"
        "(表单字段/按钮/链接);交互元素清单是页面真实能力的直接证据,设计 UI/功能场景时优先依据它建模。\n"
        if any(str(s.get("kind") or "") == "web_page" for s in sources)
        else ""
    )
    await task_manager.emit(task_id, "stage_end", {"stage": "调研"})

    # 目标范围界定:测试目标是主驱动,素材只是参考。
    # 用户常上传整份需求文档、但目标只指向其中一个模块,这里把范围收敛成一次可见决策。
    await task_manager.emit(task_id, "stage_start", {"stage": "目标范围界定"})
    scope = build_scope(objective, corpus)
    scoped_corpus = scope.text or corpus
    await task_manager.emit(task_id, "progress", {"content": scope.note})
    await task_manager.emit(task_id, "scope", {
        "objective": objective,
        "keywords": scope.keywords,
        "matched": scope.matched,
        "match_level": scope.match_level,
        "in_scope_sections": scope.in_scope_sections,
        "total_sections": scope.total_sections,
        "excluded_titles": scope.excluded_titles,
        "note": scope.note,
    })
    await task_manager.emit(task_id, "stage_end", {"stage": "目标范围界定"})

    skill_block, loaded_skills = _load_skills(*_PHASE_SKILLS["analyze"])
    if loaded_skills:
        await task_manager.emit(task_id, "progress", {
            "content": f"已加载方法论 Skill:{', '.join(loaded_skills)},分析将遵循其规范",
        })

    await task_manager.emit(task_id, "stage_start", {"stage": "场景建模"})
    scenario_prompt = f"""你是一名资深测试架构师。基于以下测试目标与素材,建立业务场景模型。

测试目标(最高优先级,一切场景必须服务于它):{objective or '(未填写,依据素材推断)'}

{scope.prompt_block()}

素材(已按测试目标收敛;仅用于补充与测试目标相关的细节):
{scoped_corpus or '(无额外素材)'}
{web_hint}
{skill_block}

要求:
1. 场景数量由测试目标的实际复杂度决定(2-8 个),覆盖主流程(main)与异常流(exception);场景必须直接服务于上述测试目标,不得围绕素材中提到的其他功能/场景建模;宁可少而准,禁止为凑数量拆出同质或空泛场景。
2. 场景建模必须覆盖功能点矩阵中的关键功能域,并兼顾方法论规范中的风险区域(安全/数据完整性/异常处理)。
3. 每个场景评估其 point_budget(建议提取的测试点数量):简单场景 1-2 个,常规 3-4 个,复杂或高风险场景 5-6 个;不同场景的点数应当不同,禁止所有场景给相同预算。
4. 场景的 module 字段必须落在测试目标界定的范围内,不得填写被排除章节中的模块。
5. 仅输出 JSON:{{"scenarios":[{{"name":"场景名","module":"所属模块","flow_kind":"main或exception","actors":["参与角色"],"point_budget":3}}]}}
"""
    scenario_data = await _llm_json(scenario_prompt, schema=_ScenarioList)
    scenarios = []
    for i, raw in enumerate(scenario_data.scenarios[:8]):
        scenarios.append({
            "seq": i,
            "name": raw.name,
            "module": (raw.module or "").strip() or None,
            "flow_kind": raw.flow_kind,
            "actors": [str(a) for a in raw.actors],
            "point_budget": max(1, min(int(raw.point_budget or 3), 8)),
        })
    await task_manager.emit(task_id, "scenario_map", {"scenarios": scenarios})
    await task_manager.emit(task_id, "stage_end", {"stage": "场景建模"})

    await task_manager.emit(task_id, "stage_start", {"stage": "提取测试点"})
    all_points: list[dict] = []

    # 自动模式:总量 = 各场景自评预算之和(随素材复杂度自然伸缩);
    # 指定数量:按场景预算比例分配,保证总量精确等于 count
    budgets = [max(1, int(sc.get("point_budget") or 3)) for sc in scenarios]
    if count > 0:
        total_budget = sum(budgets) or len(scenarios)
        planned_counts = [count * b // total_budget for b in budgets]
        remainder = count - sum(planned_counts)
        order = sorted(range(len(budgets)), key=lambda idx: budgets[idx], reverse=True)
        for i in range(remainder):
            planned_counts[order[i % len(order)]] += 1
    else:
        planned_counts = budgets
    planned = [(sc, w) for sc, w in zip(scenarios, planned_counts) if w > 0]

    points_skill_block, _ = _load_skills(*_PHASE_SKILLS["extract_points"])

    async def _extract_scenario_points(sc: dict, wanted: int) -> list[_PointOut]:
        point_prompt = f"""你是一名资深测试设计师。针对场景「{sc['name']}」提取 {wanted} 个可评审的测试点。

测试目标:{objective or '(未填写)'}
{scope.prompt_block()}
场景模块:{sc.get('module') or '通用'}
场景类型:{'异常流' if sc['flow_kind'] == 'exception' else '主流程'}

素材原文(已按测试目标收敛,可引用;范围外内容一律忽略):
{scoped_corpus[:SCENARIO_CORPUS_CHARS] or '(无)'}
{web_hint}
{points_skill_block}

要求:
1. 每个测试点必须服务于上述测试目标与当前场景,不得设计素材中其他功能/场景的测试点,尤其不得覆盖"已排除章节"里的功能。
2. 测试点必须覆盖方法论规范中的测试维度(功能/数据/规则/状态/交互/权限/异常/性能),关键字段必须考虑边界与无效等价类。
3. 每个测试点给出: title(简明标题), intent(测试意图,1-2 句), module, test_category(取值 functional/ui/api/performance/security), priority_suggested(P0~P3), design_methods(从 {json.dumps(DESIGN_METHODS, ensure_ascii=False)} 中选), source_quotes(原文引用数组,元素 {{"source":"来源名","quote":"原文摘录"}},无原文可引时给空数组并基于经验推断)。
4. {_types_hint(case_types, payload.get('per_type_counts'))}
5. {_priority_hint(priority)}
6. 仅输出 JSON:{{"points":[...]}}
"""
        data = await _llm_json(point_prompt, schema=_PointList)
        return data.points[:wanted]

    extract_results = await _gather_bounded(
        [_extract_scenario_points(sc, wanted) for sc, wanted in planned]
    )

    async with async_session_factory() as session:
        # 版本归档:本批次产出的测试点/用例归入指定版本或项目下一个新版本
        from deeptutor.testlab_backend.services import testcase_gen_service as _svc

        requested_ver_raw = (payload.get("version") or "").strip()
        requested_ver = None
        if requested_ver_raw:
            try:
                requested_ver = int(requested_ver_raw)
            except ValueError:
                requested_ver = None
        case_version = requested_ver
        if case_version is None:
            case_version = await _svc.TestcaseGenService(session).next_case_version(task.project_id)

        batch = TCAnalysisBatch(
            project_id=task.project_id,
            user_id=task.user_id,
            objective=objective,
            mode=payload.get("mode") or "review",
            status="running",
            sources=sources,
            requested_count=count,
            case_types=case_types,
            per_type_counts=payload.get("per_type_counts") or {},
            priority_bias=priority,
            task_id=task_id,
            case_version=case_version,
        )
        session.add(batch)
        await session.flush()
        batch_id = batch.id

        # 批次 ID 回写任务入参,取消/重试时可关联批次
        task_row = await session.get(TCTask, task_id)
        if task_row is not None:
            task_row.payload = {**(task_row.payload or {}), "batch_id": str(batch_id)}
            session.add(task_row)

        scenario_rows: list[TCScenario] = []
        for sc in scenarios:
            # point_budget 只是分配测试点数量的临时预算,不是 TCScenario 的列;
            # 混进模型构造会报 "invalid keyword argument"(原平台既有 bug)
            row = TCScenario(
                batch_id=batch_id,
                **{k: v for k, v in sc.items() if k != "point_budget"},
            )
            session.add(row)
            scenario_rows.append(row)
        await session.flush()

        scenario_id_map = {sc["name"]: row.id for sc, row in zip(scenarios, scenario_rows)}

        # 指定数量时作为全局总量上限;自动模式(None)由各场景预算自然伸缩。
        # 原代码引用了不存在的 budget 变量(重构残留,NameError),此处补回定义。
        budget = count if count > 0 else None

        for (sc, _wanted), extracted in zip(planned, extract_results):
            if extracted is None:
                # 单场景失败不拖垮整个批次,但让前端可见
                await task_manager.emit(task_id, "progress", {
                    "content": f"场景「{sc['name']}」测试点提取失败,已跳过,可在重试任务中补偿",
                })
                continue
            for raw in extracted:
                if budget is not None and len(all_points) >= budget:
                    break
                quotes = _verify_source_quotes([
                    {
                        "kind": "requirement_text",
                        "source": q.source,
                        "quote": q.quote[:2000],
                    }
                    for q in raw.source_quotes[:5]
                ], corpus)
                module = (raw.module or sc.get("module") or "").strip() or None
                point = {
                    "batch_id": batch_id,
                    "scenario_id": scenario_id_map.get(sc["name"]),
                    "module": module,
                    "title": raw.title[:500],
                    "intent": (raw.intent.strip() if raw.intent else None),
                    "test_category": raw.test_category,
                    "priority_suggested": raw.priority_suggested,
                    "design_methods": [m for m in raw.design_methods if m],
                    "source_quotes": quotes,
                    "review_state": "approved" if (payload.get("mode") == "direct") else "pending",
                    "is_manual": False,
                    "case_version": case_version,
                }
                row = TCTestPoint(**point)
                session.add(row)
                await session.flush()
                all_points.append(point)
                await task_manager.emit(task_id, "test_point", {
                    "index": len(all_points) - 1,
                    "total": budget or sum(planned_counts),
                    "point": {"id": str(row.id), "scenario": sc["name"], **{k: point[k] for k in ("title", "module", "test_category", "priority_suggested", "design_methods", "source_quotes", "review_state")}},
                })

        batch.scenario_count = len(scenario_rows)
        batch.point_count = len(all_points)
        batch.status = "done"
        await session.commit()

    await task_manager.emit(task_id, "analysis_summary", {
        "analysis_batch_id": str(batch_id),
        "scenario_count": len(scenarios),
        "point_count": len(all_points),
        "review_state": "approved" if payload.get("mode") == "direct" else "pending",
    })
    await task_manager.emit(task_id, "stage_end", {"stage": "提取测试点"})

    if payload.get("mode") == "direct":
        result = await _run_generate_inner(task_id, task, payload, batch_id)
        return {
            "batch_id": str(batch_id),
            "scenario_count": len(scenarios),
            "point_count": len(all_points),
            **result,
        }
    return {"batch_id": str(batch_id), "scenario_count": len(scenarios), "point_count": len(all_points)}


async def _run_generate_inner(task_id: UUID, task: TCTask, payload: dict, batch_id: UUID | None) -> dict:
    await task_manager.emit(task_id, "stage_start", {"stage": "生成用例"})
    cases_per_point = max(1, min(int(payload.get("cases_per_point") or 1), 3))
    generated = 0
    deterministic_issue_count = 0

    async with async_session_factory() as session:
        query = select(TCTestPoint).where(TCTestPoint.review_state.in_(["approved", "edited"]))
        if payload.get("point_ids"):
            ids = [UUID(str(i)) for i in payload["point_ids"]]
            query = query.where(TCTestPoint.id.in_(ids))
        elif batch_id:
            query = query.where(TCTestPoint.batch_id == batch_id)
        elif payload.get("batch_id"):
            query = query.where(TCTestPoint.batch_id == UUID(str(payload["batch_id"])))
        else:
            raise ValueError("缺少生成目标(批次或测试点)")
        rows = (await session.execute(query.order_by(TCTestPoint.created_at))).scalars().all()
        if not rows:
            raise ValueError("没有已通过评审的测试点,请先完成评审")
        resolved_batch_id = batch_id or (UUID(str(payload["batch_id"])) if payload.get("batch_id") else rows[0].batch_id)

        total = len(rows) * cases_per_point
        style_block, style_count = await _load_style_exemplars(session, task.project_id)
        if style_count:
            await task_manager.emit(task_id, "progress", {
                "content": f"已加载 {style_count} 条已采纳用例作为风格范例",
            })
        case_skill_block, loaded_case_skills = _load_skills(*_PHASE_SKILLS["generate"])
        if loaded_case_skills:
            await task_manager.emit(task_id, "progress", {
                "content": f"已加载方法论 Skill:{', '.join(loaded_case_skills)},用例设计将遵循其规范",
            })

        async def _gen_point_cases(point: TCTestPoint) -> list[_CaseOut]:
            case_prompt = f"""你是一名资深测试设计师。基于以下测试点生成 {cases_per_point} 条结构化测试用例。

测试目标:{(payload.get('objective') or '').strip() or '(依据测试点推断)'}
测试点标题:{point.title}
测试意图:{point.intent or '(无)'}
测试类别:{point.test_category}
建议优先级:{point.priority_suggested}
设计方法:{','.join(point.design_methods) or '不限'}
{style_block}
{case_skill_block}

要求:
1. 严格按 skill 规范选择设计技术(输入有范围→等价类+边界值;多条件组合→决策表;状态机→状态转换;多步流程→场景法;多参数→pairwise),design_methods 字段记录实际使用的方法。
2. 每条用例必须能直接落到团队 Excel 用例表的一行,14 列逐列遵循《团队用例 Excel 模板规范》的写法,不要自创字段或改写列含义:
   - module_abbr = 模块缩写,2-4 位大写字母(中文取拼音首字母:管理后台→GLHT、账户管理→ZHGL;英文取词首字母:API Key→AK);同一模块在本次输出里必须用同一个缩写;编号由系统按 TC-模块缩写-三位序号 拼装,不要自己写编号
   - module = 所属模块(一级,如"管理后台");sub_module = 二级菜单(如"用户管理",无二级结构留空);feature_point = 功能点(本行实际被测功能名,如"用户管理模块功能",禁止多行共用同一个值)
   - case_type = 子类型(取值 {json.dumps(CASE_TYPES)}),test_category = 大类(取值 {json.dumps(TEST_CATEGORIES)});表格里显示为"大类/子类型",且只能是:功能/正常、功能/界面、功能/边界、功能/异常、功能/实时性、功能/权限、功能/安全(接口类用 接口/正常 等)
   - priority = 需求素材里明确写了优先级/等级(P0、P1、高、核心等)就照它定档;素材没写才按风险判定(主流程/资金/权限/数据正确性→P0 或 P1,一般功能→P2,UI 文案与低频操作→P3);只写 P0/P1/P2/P3
   - title = 测试目的:一句话"验证……",结尾不加句号,如"验证添加平台管理员"
   - preconditions = 前置条件:单句(如"超级管理员登录")或换行编号"1.企业管理员账户登录\\n2.账户已充值余额";只写执行前已存在的状态,不写操作
   - steps = 测试步骤数组(2-6 项,元素 {{"action":"操作","expected":"该步预期"}});action 动词开头且一个动作一步(点击/输入/选择/查看/保存/切换/核对),导出时按"1.动作"换行、序号后不留空格
   - expected_result = 预期结果:单句结论(如"显示平台管理员创建成功,并且可以登录成功"),或多验证点换行编号"1.……\\n2.……";多条步骤共用同一判定时把序号用"、"合并成一行(如"2、3、5、6提示:长度:2~32字符"),连续区间用"~"(如"4~6测试通过");每一项都必须可客观判定(具体文案/字段值/页面元素/状态码/余额数值/记录状态),禁止"显示正确""正常运行""功能可用"
   - test_data = 测试数据:表单类逐行"1.字段名:值"(如"1.登录用户名:test-1\\n2.密码:test123456\\n3.状态:启用");边界类逐行"1.null\\n2.a\\n3.aaaaaaaaaaaaaaaaaaaaa(21位)";项号必须与步骤/预期项号一一对应;无特殊数据写"无"
   - related_interface = 关联接口/依赖,多个用"、"连接(如"用户管理接口、RBAC"),没有写"无"或留空
   - remarks = 备注:只写待确认的产品问题/风险,可口语化可带问号(如"admin 允许改密码吗?");不写设计方法、需求编号、套话;没有就留空
   - 执行结果列一律不产出(生成时为空,执行后人工回填)
3. 不得臆造素材里没有的功能;测试点明确要求但素材未覆盖的细节,按行业通用做法补全并保持可执行。
4. 仅输出 JSON:{{"cases":[...]}}
"""
            data = await _llm_json(case_prompt, schema=_CaseList)
            return data.cases[:cases_per_point]

        # 有界并发调用 LLM,落库与事件仍按测试点顺序进行,保证事件顺序稳定
        gen_results = await _gather_bounded([_gen_point_cases(p) for p in rows])

        # 编号按「TC-模块缩写-三位序号」生成,同模块沿用既有缩写并接续序号
        module_abbrs, module_seqs = await _load_case_no_state(session, task.project_id)

        for point, raw_cases in zip(rows, gen_results):
            if not raw_cases:
                if raw_cases is None:
                    await task_manager.emit(task_id, "progress", {
                        "content": f"测试点「{point.title[:60]}」用例生成失败,已跳过,可重新生成",
                    })
                continue

            for raw in raw_cases:
                steps = [
                    {"step": si + 1, "action": st.action, "expected": st.expected}
                    for si, st in enumerate(raw.steps[:8])
                ]
                module_name = (raw.module or point.module or "").strip()
                case_row = TCLibraryCase(
                    project_id=task.project_id,
                    user_id=task.user_id,
                    batch_id=resolved_batch_id,
                    case_no=_next_case_no(module_name, raw.module_abbr, module_abbrs, module_seqs),
                    title=raw.title[:500],
                    module=module_name or None,
                    sub_module=(raw.sub_module or "").strip() or None,
                    feature_point=(raw.feature_point or "").strip() or None,
                    case_type=raw.case_type,
                    test_category=raw.test_category,
                    priority=raw.priority,
                    design_methods=[m for m in raw.design_methods if m] or point.design_methods,
                    preconditions=(raw.preconditions or "").strip() or None,
                    steps=steps,
                    expected_result=(raw.expected_result or "").strip() or None,
                    test_data=(raw.test_data or "").strip() or None,
                    related_interface=(raw.related_interface or "").strip() or None,
                    remarks=(raw.remarks or "").strip() or None,
                    requirement_ref=(payload.get("objective") or "")[:500] or None,
                    source_quotes=point.source_quotes or [],
                    point_ids=[str(point.id)],
                    status="draft",
                    case_version=point.case_version,
                )
                session.add(case_row)
                generated += 1
                # 确定性内容快检(附加键,不改动既有事件字段;schema 管不住的内容质量问题透出给前端)
                det_issues = evaluate_pipeline_case(case_row.expected_result, case_row.test_data)
                deterministic_issue_count += len(det_issues)
                await task_manager.emit(task_id, "case", {
                    "index": generated - 1,
                    "total": total,
                    "case": {
                        "case_no": case_row.case_no,
                        "title": case_row.title,
                        "module": case_row.module,
                        "sub_module": case_row.sub_module,
                        "feature_point": case_row.feature_point,
                        "case_type": case_row.case_type,
                        "test_category": case_row.test_category,
                        "priority": case_row.priority,
                        "design_methods": case_row.design_methods,
                        "preconditions": case_row.preconditions,
                        "steps": steps,
                        "expected_result": case_row.expected_result,
                        "test_data": case_row.test_data,
                        "related_interface": case_row.related_interface,
                        "remarks": case_row.remarks,
                        "deterministic_issues": det_issues,
                        "status": "draft",
                    },
                })
            await session.commit()

        batch = await session.get(TCAnalysisBatch, resolved_batch_id)
        if batch:
            batch.case_count = (batch.case_count or 0) + generated
            await session.commit()

    if generated == 0:
        raise ValueError("用例生成失败:模型未产出任何用例")
    await task_manager.emit(task_id, "batch_summary", {
        "analysis_batch_id": str(resolved_batch_id),
        "generated": generated,
        "requested": len(rows) * cases_per_point,
        "deterministic_issue_count": deterministic_issue_count,
    })
    await task_manager.emit(task_id, "stage_end", {"stage": "生成用例"})
    return {"batch_id": str(resolved_batch_id), "case_count": generated}


async def _run_expert_review_pipeline(task_id: UUID, task: TCTask, payload: dict) -> dict:
    async with async_session_factory() as session:
        query = select(TCTestPoint).where(TCTestPoint.review_state == "pending")
        if payload.get("point_ids"):
            ids = [UUID(str(i)) for i in payload["point_ids"]]
            query = select(TCTestPoint).where(TCTestPoint.id.in_(ids))
        elif payload.get("batch_id"):
            query = query.where(TCTestPoint.batch_id == UUID(str(payload["batch_id"])))
        else:
            raise ValueError("缺少评审目标(批次或测试点)")
        rows = (await session.execute(query.order_by(TCTestPoint.created_at))).scalars().all()
        if not rows:
            raise ValueError("没有待评审的测试点")

        total = len(rows)
        verdicts = {"approve": 0, "reject": 0, "uncertain": 0}
        from datetime import datetime, timezone

        review_skill_block, loaded_review_skills = _load_skills(*_PHASE_SKILLS["expert_review"])
        if loaded_review_skills:
            await task_manager.emit(task_id, "progress", {
                "content": f"已加载方法论 Skill:{', '.join(loaded_review_skills)},评审将按其质量维度执行",
            })

        async def _review_point(point: TCTestPoint) -> tuple[str, str]:
            prompt = f"""你是一名测试评审专家。请对以下测试点给出评审结论,评审依据为下方 quality-review 规范的四个质量维度(完整性/准确性/有效性/可执行性)。

测试目标:{(payload.get('objective') or '').strip() or '(未提供)'}
测试点标题:{point.title}
测试意图:{point.intent or '(无)'}
测试类别:{point.test_category}
建议优先级:{point.priority_suggested}
溯源引用:{json.dumps(point.source_quotes or [], ensure_ascii=False)[:2000] or '(无原文引用)'}
{review_skill_block}

要求:仅输出 JSON {{"verdict":"approve/reject/uncertain","comment":"一句话理由(引用具体质量问题)"}}
- approve: 测试点有效、可测、对目标有独到覆盖价值
- reject: 与其他测试点重复/不可测/与目标无关/属于臆造的需求外功能
- uncertain: 信息不足或有疑虑,建议人工修改
"""
            data = await _llm_json(prompt, schema=_VerdictOut)
            return data.verdict, (data.comment.strip()[:500] or "模型未给出结论")

        review_results = await _gather_bounded([_review_point(p) for p in rows])

        for idx, (point, result) in enumerate(zip(rows, review_results)):
            if result is None:
                verdict, comment = "uncertain", "专家评审调用失败,请人工复核"
            else:
                verdict, comment = result

            point.expert_verdict = verdict
            point.expert_comment = comment
            point.expert_reviewed_at = datetime.now(timezone.utc)
            verdicts[verdict] += 1
            await session.commit()
            await task_manager.emit(task_id, "expert_review_progress", {
                "done": idx + 1,
                "total": total,
                "point_id": str(point.id),
                "verdict": verdict,
                "comment": comment,
            })

    await task_manager.emit(task_id, "expert_review_summary", {
        "total": total,
        **verdicts,
    })
    return {"total": total, **verdicts}


async def _run_task(task_id: UUID) -> None:
    """任务执行外壳:状态机 + 事件收尾"""
    try:
        async with async_session_factory() as session:
            task = await session.get(TCTask, task_id)
            if not task:
                return
            task.status = "running"
            await session.commit()
            payload = dict(task.payload or {})
            kind = task.kind
            project_id = task.project_id
            user_id = task.user_id

        await task_manager.emit(task_id, "task_id", {"task_id": str(task_id), "kind": kind})

        class _TaskRef:
            pass

        ref = _TaskRef()
        ref.project_id = project_id
        ref.user_id = user_id

        if kind == "analyze":
            result = await _run_analyze_pipeline(task_id, ref, payload)
        elif kind == "generate":
            result = await _run_generate_inner(task_id, ref, payload, None)
        elif kind == "expert_review":
            result = await _run_expert_review_pipeline(task_id, ref, payload)
        else:
            raise ValueError(f"未知任务类型: {kind}")

        async with async_session_factory() as session:
            task = await session.get(TCTask, task_id)
            if task:
                task.status = "done"
                task.result = result or {}
                await session.commit()
        await task_manager.emit(task_id, "complete", {})

    except asyncio.CancelledError:
        async with async_session_factory() as session:
            task = await session.get(TCTask, task_id)
            if task:
                task.status = "cancelled"
                await session.commit()
                if task.payload and (task.payload.get("batch_id") or task.kind == "analyze"):
                    batch_id = (task.payload or {}).get("batch_id") or (task.result or {}).get("batch_id")
                    if batch_id:
                        batch = await session.get(TCAnalysisBatch, UUID(str(batch_id)))
                        if batch and batch.status == "running":
                            batch.status = "cancelled"
                            await session.commit()
        await task_manager.emit(task_id, "cancelled", {"task_id": str(task_id)})
    except Exception as exc:
        logger.exception("testcase task %s failed", task_id)
        async with async_session_factory() as session:
            task = await session.get(TCTask, task_id)
            if task:
                task.status = "error"
                task.error = str(exc)[:2000]
                await session.commit()
        await task_manager.emit(task_id, "error", {"content": str(exc)[:500]})


async def create_task(project_id: UUID, user_id: UUID, kind: str, payload: dict) -> TCTask:
    async with async_session_factory() as session:
        task = TCTask(project_id=project_id, user_id=user_id, kind=kind, status="pending", payload=payload)
        session.add(task)
        await session.commit()
        await session.refresh(task)
        task_id = task.id

    task_manager.start(task_id, _run_task(task_id))
    return task


async def retry_task(task: TCTask) -> None:
    if task.status in ("pending",) and task_manager.has_runner(task.id):
        raise ValueError("任务已在执行中")
    task_manager.reset(task.id)
    async with async_session_factory() as session:
        await session.execute(delete(TCTaskEvent).where(TCTaskEvent.task_id == task.id))
        row = await session.get(TCTask, task.id)
        if row:
            row.status = "pending"
            row.error = None
            row.result = {}
            await session.commit()
    task_manager.start(task.id, _run_task(task.id))


async def cancel_task(task: TCTask) -> bool:
    cancelled = await task_manager.cancel(task.id)
    if not cancelled and task.status in ("pending", "running"):
        # 运行时已丢失(重启等),直接落终态
        async with async_session_factory() as session:
            row = await session.get(TCTask, task.id)
            if row:
                row.status = "cancelled"
                await session.commit()
        cancelled = True
    return cancelled


async def recover_running_tasks() -> None:
    """服务重启后:遗留 running/pending 任务标记为 error"""
    async with async_session_factory() as session:
        rows = (await session.execute(
            select(TCTask).where(TCTask.status.in_(["pending", "running"]))
        )).scalars().all()
        for row in rows:
            row.status = "error"
            row.error = "服务重启,任务中断,可重试"
        if rows:
            await session.commit()
            logger.info("recovered %d interrupted testcase tasks", len(rows))

"""以测试目标为纲,界定本次用例生成的范围。

用户上传的往往是一整份需求文档,而测试目标常常只指向其中一个模块
(例如"编写管理后台模块的测试案例")。旧实现把整份素材交给模型,靠一句
"与目标无关的内容必须忽略"的提示词约束,结果模型仍会顺着文档把其它模块一起铺开。

本模块把这件事做成一次可见、可解释的决策:
1. 从测试目标里解析出范围关键词(去掉"编写/设计/测试案例"这类动作词);
2. 把素材按章节(标题/来源标记)切段,逐段与关键词匹配打分;
3. 只保留命中的章节(过短时补相邻章节做上下文),其余章节列为"已排除";
4. 素材里完全找不到目标词时,明确回报"未命中"并退回全文,不静默缩小范围。

输出的文本仍是素材原文片段,因此下游 source_quotes 的原文校验不会失效。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# 目标里的动作词/客套词:它们描述"要做什么",不描述"做哪个范围"
_GENERIC_WORDS = (
    "测试用例", "测试案例", "用例", "案例", "场景", "功能点",
    "帮我", "麻烦", "请", "本次", "这次", "针对", "围绕", "基于", "根据",
    "编写", "设计", "生成", "补充", "完善", "梳理", "列出", "输出", "产出",
    "覆盖", "验证", "检查", "测试", "需要", "要求", "主要", "重点", "目标",
    "全部", "所有", "部分", "关于", "以及", "并且", "还要", "顺便", "先", "再",
    "的", "了", "和", "与", "及", "对", "为", "把", "在",
)

# 范围词的常见后缀:剥离后剩下的才是模块名本身
_SCOPE_SUFFIXES = (
    "子模块", "子系统", "模块", "功能", "页面", "系统", "接口", "部分",
    "相关", "方面", "内容", "需求", "流程", "章节", "规格",
)

# 剥离动作词后仍可能剩下的量词/动词碎片:它们不是范围,出现了也不该缩小素材
_TOKEN_STOPLIST = {
    "写", "做", "写一批", "做一批", "一批", "一些", "几个", "这些", "那些",
    "批量", "重新", "简单", "基本", "初步", "完整", "详细", "全面", "一下",
    "版本", "一份", "一套", "两组", "三个",
}

_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s*(\S.*?)\s*$")
_SOURCE_MARK = re.compile(r"^\s*【来源[:：].*?】\s*$")
_CLAUSE_SPLIT = re.compile(r"[，,。；;、\n\r]+")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")
_ASCII_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_.\-]{1,}")


@dataclass
class ObjectiveScope:
    """一次范围界定结果。"""

    objective: str
    keywords: list[str] = field(default_factory=list)
    weak_keywords: list[str] = field(default_factory=list)
    match_level: str = "none"  # strong / weak / none
    total_sections: int = 0
    in_scope_sections: int = 0
    text: str = ""
    excluded_titles: list[str] = field(default_factory=list)
    note: str = ""

    @property
    def matched(self) -> bool:
        return self.match_level in {"strong", "weak"}

    def prompt_block(self) -> str:
        """给场景建模/测试点提示词用的范围声明。"""
        if self.total_sections == 0:
            return "本次无素材,范围完全由测试目标决定。"
        if not self.matched:
            return (
                "素材中未找到与该测试目标直接对应的章节,范围完全由测试目标决定;"
                "下方素材仅作背景参考,禁止围绕素材里其它模块建模。"
            )
        level = "精确命中" if self.match_level == "strong" else "近似命中"
        block = (
            f"本次生成范围(由测试目标界定,{level}「{'、'.join(self.keywords)}」):"
            f"素材 {self.total_sections} 段中命中 {self.in_scope_sections} 段"
        )
        if self.excluded_titles:
            block += (
                "\n已排除的素材章节(与测试目标无关,禁止为其中任何功能建模):"
                + "、".join(self.excluded_titles)
            )
        return block


def _strip_generic(text: str) -> str:
    result = text or ""
    # 长词优先,避免"测试用例"被"用例"先拆掉
    for word in sorted(_GENERIC_WORDS, key=len, reverse=True):
        result = result.replace(word, " ")
    return result


def _trim_suffix(word: str) -> str:
    changed = True
    while changed and len(word) > 2:
        changed = False
        for suffix in _SCOPE_SUFFIXES:
            if word.endswith(suffix) and len(word) - len(suffix) >= 2:
                word = word[: -len(suffix)]
                changed = True
                break
    return word


def scope_keywords(objective: str) -> tuple[list[str], list[str]]:
    """从测试目标解析范围关键词,返回 (强关键词, 弱关键词)。

    强关键词是剥离动作词与"模块/功能"等后缀后的整词(如「管理后台」);
    弱关键词取强词的末两字(如「后台」),仅在强词一条都没命中时兜底,
    用来容忍文档里写成"后台管理/后台权限"这类同义变体。
    """
    strong: list[str] = []
    weak: list[str] = []
    for clause in _CLAUSE_SPLIT.split(objective or ""):
        cleaned = _strip_generic(clause)
        candidates = _CJK_RUN.findall(cleaned) + _ASCII_WORD.findall(cleaned)
        for candidate in candidates:
            word = _trim_suffix(candidate.strip())
            for piece in re.split(r"\s+", word):
                piece = piece.strip()
                if len(piece) < 2 or piece in _TOKEN_STOPLIST:
                    continue
                # 整词都是动作词/量词碎片时不算范围
                if not _strip_generic(piece).strip():
                    continue
                if not re.search(r"[\u4e00-\u9fffA-Za-z]", piece):
                    continue
                if piece not in strong:
                    strong.append(piece)
    for word in strong:
        if len(word) >= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", word):
            tail = word[-2:]
            if tail not in strong and tail not in weak:
                weak.append(tail)
    return strong[:8], weak[:8]


def _sectionize(corpus: str, max_chars: int = 1800) -> list[tuple[str, str, str]]:
    """把素材切成 (章节标题, 上级标题链, 文本) 段;超长章节按段落再切。

    上级标题链用于打分:像「## 2.3 审计日志」这类子章节本身不含"管理后台"
    四个字,但它的父章节就是管理后台,必须继承父级范围才不会被误排除。
    """
    items: list[tuple[str, str, str]] = []
    title = ""
    context = ""
    stack: list[tuple[int, str]] = []
    buffer: list[str] = []

    def push_item(block: str) -> None:
        if not block.strip():
            return
        if len(block) <= max_chars:
            items.append((title, context, block))
            return
        chunk: list[str] = []
        size = 0
        for paragraph in re.split(r"\n\s*\n", block):
            if not paragraph.strip():
                continue
            while len(paragraph) > max_chars:
                if chunk:
                    items.append((title, context, "\n\n".join(chunk)))
                    chunk, size = [], 0
                items.append((title, context, paragraph[:max_chars]))
                paragraph = paragraph[max_chars:]
            if size + len(paragraph) > max_chars and chunk:
                items.append((title, context, "\n\n".join(chunk)))
                chunk, size = [], 0
            chunk.append(paragraph)
            size += len(paragraph)
        if chunk:
            items.append((title, context, "\n\n".join(chunk)))

    def flush() -> None:
        nonlocal buffer
        if buffer:
            push_item("\n".join(buffer).strip("\n"))
        buffer = []

    for line in (corpus or "").splitlines():
        heading = _HEADING.match(line)
        if heading or _SOURCE_MARK.match(line):
            flush()
            if heading:
                level = len(heading.group(1))
                while stack and stack[-1][0] >= level:
                    stack.pop()
                context = " / ".join(name for _, name in stack)
                stack.append((level, heading.group(2).strip()))
                title = line.strip()
            else:
                # 新的来源文档:标题层级重新开始
                stack = []
                context = ""
                title = ""
            buffer.append(line)
            continue
        buffer.append(line)
    flush()
    return items


def _score(text: str, keywords: list[str]) -> int:
    score = 0
    for word in keywords:
        count = text.count(word)
        if count:
            score += count * (3 if len(word) >= 4 else 2)
    return score


def _clean_title(title: str) -> str:
    if not title or _SOURCE_MARK.match(title):
        return ""
    cleaned = _HEADING.sub(lambda m: m.group(2), title or "").strip()
    return cleaned or title.strip()


def build_scope(
    objective: str,
    corpus: str,
    *,
    budget: int = 24000,
    context_floor: int = 1200,
    max_excluded_titles: int = 6,
) -> ObjectiveScope:
    """按测试目标裁剪素材,返回范围结果(文本仍是原文片段)。"""
    scope = ObjectiveScope(objective=(objective or "").strip(), text=(corpus or "").strip())
    if not scope.text:
        scope.note = "未提供生成素材,范围完全由测试目标决定"
        return scope

    items = _sectionize(scope.text)
    scope.total_sections = len(items)
    if not items:
        return scope

    strong, weak = scope_keywords(objective)
    scope.keywords, scope.weak_keywords = strong, weak
    if not strong:
        scope.note = "测试目标过于笼统,未解析出范围关键词;素材全文作为参考,请把目标写到模块级"
        return scope

    # 打分时要带上父级标题链,否则「## 2.3 审计日志」会脱离「2 管理后台」被误排除
    scored_text = [f"{context}\n{body}" for _, context, body in items]
    scores = [_score(text, strong) for text in scored_text]
    level = "strong"
    if not any(scores):
        scores = [_score(text, weak) for text in scored_text]
        level = "weak" if any(scores) else "none"
    if level == "none":
        scope.match_level = "none"
        scope.note = (
            f"素材中未出现「{'、'.join(strong)}」相关章节,已按测试目标直接设计;"
            "素材仅作背景参考"
        )
        return scope

    chosen = {index for index, value in enumerate(scores) if value > 0}
    # 命中片段过短时只补"该章节自己的子章节"(父标题相同),绝不把无关的同级模块带进来
    if sum(len(items[index][2]) for index in chosen) < context_floor:
        for index in list(chosen):
            parent = _clean_title(items[index][0])
            if not parent:
                continue
            for other, (other_title, other_context, _) in enumerate(items):
                if other in chosen or not other_context:
                    continue
                if parent in [part.strip() for part in other_context.split("/")]:
                    chosen.add(other)

    ordered = sorted(chosen)
    picked: list[str] = []
    used = 0
    for index in ordered:
        piece = items[index][2]
        if used and used + len(piece) > budget:
            break
        picked.append(piece)
        used += len(piece)

    scope.match_level = level
    scope.in_scope_sections = len(chosen)
    scope.text = "\n\n".join(picked).strip()

    seen: list[str] = []
    for index, (title, context, _) in enumerate(items):
        if index in chosen:
            continue
        name = _clean_title(title)
        if not name:
            continue
        full = f"{context} / {name}" if context else name
        if full not in seen:
            seen.append(full)
    if len(seen) > max_excluded_titles:
        scope.excluded_titles = seen[:max_excluded_titles] + [f"等 {len(seen)} 个章节"]
    else:
        scope.excluded_titles = seen

    hit_word = "、".join(strong) if level == "strong" else "、".join(weak)
    prefix = "精确命中" if level == "strong" else "近似命中"
    scope.note = (
        f"目标范围:{prefix}「{hit_word}」,素材 {len(items)} 段中保留 "
        f"{len(chosen)} 段({used} 字),其余已排除"
    )
    if level == "weak":
        scope.note += f"(未精确出现「{'、'.join(strong)}」)"
    return scope

"""测试用例产物确定性质量校验。

凡能正则/结构判定的规则,不交给 LLM 裁判。
与 quality_eval.runner 的 GEval(LLM-as-judge)互补:
本模块输出确定性分项 pass/fail,可被 skill_evolution_replay 的评测后处理直接调用,
也可作为独立 CLI 对落盘的用例产物文件做门禁。

规则集(对齐 .claude/skills/testcase 六技能的硬红线):
  R01 需求矩阵含 REQ 编号(可追溯性)
  R02 用例编号存在且全局唯一(历史同 id 汇总表+详情块重复出现不算重复)
  R03 每条用例 13 列团队字段齐全(12 必填: 关联接口/依赖允许留空)
  R04 每条用例预期结果含至少一条机器可判定断言
  R05 预期结果禁含模糊词红线(正确显示/正常/稍后/整条仅"操作成功"等)
  R06 测试数据禁含占位描述(有效数据/合理值/合法输入/任意值等)
  R07 每条用例回挂 REQ- 编号(防臆造需求外功能)
  R08 弱断言检测(仅"HTTP 200/返回成功/正常跳转"类笼统断言且无强断言)
  R09 每条用例标注 P0-P3 优先级
  R10 若产物含质量评审段,必须含完整性/准确性/有效性/可执行性四维+综合评分
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

# ---------- 基础正则 ----------

_REQ_ID_RE = re.compile(r"\bREQ-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*\d\b")
_TC_HEADER_RE = re.compile(r"^#{1,6}\s*[^\n|]{0,40}?(TC-[A-Za-z0-9][A-Za-z0-9-]*)", re.M)
_TC_VERTICAL_RE = re.compile(r"用例编号\*{0,2}\s*[|｜:：]\s*\**(TC-[A-Za-z0-9][A-Za-z0-9-]*)")

REQUIRED_CASE_FIELDS = [
    "用例编号", "所属模块", "二级菜单", "功能点", "用例类型", "优先级",
    "测试目的", "前置条件", "测试步骤", "预期结果", "测试数据", "备注",
]

ASSERTION_MARKERS = [
    re.compile(r"(状态码|返回码|响应码|HTTP)\s*[:：]?\s*[1-5]\d\d"),
    re.compile(r"\bHTTP\s+[1-5]\d\d\b"),
    re.compile(r"[1-5]\d\d\s*(错误|状态码)"),
    re.compile(r"字段.{0,12}(等于|为\s*[\"'「『`]?|包含|非空|为空)"),
    re.compile(r"[\"'「『`][\w一-鿿]{1,32}[\"'』」'`]\s*字段?(等于|为|包含)"),
    re.compile(r"(数据库|数据表|缓存|表中|DB).{0,20}(记录|新增|更新|删除|存在|不存在|无新增|一致)"),
    re.compile(r"(页面|列表|弹窗|Toast|提示|按钮|元素|搜索).{0,14}(显示|可见|消失|禁用|提示|文案|检索到|可检索)"),
    re.compile(r"跳转(至|到)?.{0,6}[/\w一-鿿]"),
    re.compile(r"(返回|响应)(体|结果|内容).{0,16}(包含|等于|为)"),
    re.compile(r"提示[「『\"'【<].{1,30}[」』\"'】>]"),  # 页面提示「具体文案」
]

# 预期结果中的模糊词(整串出现即命中)
VAGUE_PATTERNS = [
    re.compile(r"正确?(显示|提示|响应|返回|处理)"),
    re.compile(r"(显示|响应|返回|处理|运行)正确"),
    re.compile(r"正常(显示|运行|工作|跳转|返回|响应)"),
    re.compile(r"(合适|适当|美观)"),
    re.compile(r"等待(片刻|一会|稍候)|稍后"),
    # 整条断言只有“xx成功/失败”而无其它内容(兼容表格行尾管道符)
    re.compile(r"^(?:[\s\d.、·\-]*)(?:操作|登录|提交|保存|创建|删除|请求|返回|调用|注册|支付)(成功|失败)[。.!]?(?:\s*[|｜])?\s*$", re.M),
]

# 测试数据占位描述
PLACEHOLDER_PATTERNS = [
    re.compile(p) for p in ("有效数据", "合理值", "合法输入", "任意值", "某值", "数据略", "内容略")
]

# 弱断言: 仅是笼统成功信号
WEAK_SIGNAL_RE = re.compile(
    r"(HTTP\s*2\d\d|状态码\s*[:：]?\s*200|返回成功|操作成功|请求成功|调用成功|无报错|正常(显示|跳转|返回))"
)

_PRIORITY_RE = re.compile(r"P[0-3](?![\d.])")

REVIEW_KEYWORDS = ("质量评审", "评审报告", "评审摘要")
REVIEW_REQUIRED = ["完整性", "准确性", "有效性", "可执行性", "综合评分"]


@dataclass
class RuleResult:
    rule_id: str
    name: str
    passed: bool
    score: float
    weight: int = 1
    details: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "passed": self.passed,
            "score": round(self.score, 3),
            "weight": self.weight,
            "details": self.details,
        }


@dataclass
class DeterministicReport:
    score: float
    verdict: str
    rules: list[RuleResult]
    keyword_coverage: float | None = None

    def to_dict(self) -> dict:
        return {
            "score": round(self.score, 3),
            "verdict": self.verdict,
            "keyword_coverage": (round(self.keyword_coverage, 3) if self.keyword_coverage is not None else None),
            "rules": [r.to_dict() for r in self.rules],
        }


# ---------- 结构切分 ----------

def _strip_md(text: str) -> str:
    """去掉 markdown 强调符号,便于关键词匹配。"""
    return re.sub(r"\*{1,2}", "", text)


def _extract_case_blocks(text: str) -> list[dict]:
    """抽取用例详情块。

    优先按 markdown 标题(## TC-xxx)切分;无标题结构时退化为
    竖排 13 列表(用例编号 | TC-xxx)锚点切分。
    返回 [{case_id, text}]。
    """
    blocks: list[dict] = []
    header_hits = list(_TC_HEADER_RE.finditer(text))
    if header_hits:
        for idx, hit in enumerate(header_hits):
            end = header_hits[idx + 1].start() if idx + 1 < len(header_hits) else len(text)
            blocks.append({"case_id": hit.group(1), "text": text[hit.start():end]})
        return blocks
    # 退化: 竖排表格
    col_hits = list(_TC_VERTICAL_RE.finditer(text))
    for idx, hit in enumerate(col_hits):
        start = text.rfind("\n---", 0, hit.start())
        start = hit.start() if start < 0 else start
        end = col_hits[idx + 1].start() if idx + 1 < len(col_hits) else len(text)
        blocks.append({"case_id": hit.group(1), "text": text[start:end]})
    return blocks


def _segment(block_text: str, start_kw: str) -> str:
    """取块内某字段到下一字段之间的文本段。"""
    plain = _strip_md(block_text)
    start = plain.find(start_kw)
    if start < 0:
        return ""
    end = len(plain)
    for kw in REQUIRED_CASE_FIELDS:
        if kw == start_kw:
            continue
        pos = plain.find(kw, start + len(start_kw))
        if 0 <= pos < end:
            end = pos
    return plain[start:end]


def _has_assertion(segment: str) -> bool:
    return any(marker.search(segment) for marker in ASSERTION_MARKERS)


# ---------- 各规则 ----------

def _check_r01(text: str) -> RuleResult:
    hits = _REQ_ID_RE.findall(text)
    ok = len(hits) >= 1
    return RuleResult("R01", "需求矩阵含REQ编号", ok, 1.0 if ok else 0.0, weight=2,
                      details=[] if ok else ["全文未出现任何 REQ- 编号,需求追溯断裂"])


def _check_r02(blocks: list[dict]) -> RuleResult:
    if not blocks:
        return RuleResult("R02", "用例编号存在且唯一", False, 0.0, weight=2,
                          details=["未找到任何 TC- 用例详情块"])
    ids = [b["case_id"] for b in blocks]
    dups = sorted({i for i in ids if ids.count(i) > 1})
    details = [f"用例编号重复出现: {d} (出现 {ids.count(d)} 个详情块)" for d in dups]
    ok = not dups
    return RuleResult("R02", "用例编号存在且唯一", ok, 1.0 if ok else 0.0, weight=2, details=details)


def _check_r03(blocks: list[dict]) -> RuleResult:
    if not blocks:
        return RuleResult("R03", "13列团队字段齐全", False, 0.0, weight=1, details=["无用例块可校验"])
    details: list[str] = []
    complete = 0
    for block in blocks:
        plain = _strip_md(block["text"])
        missing = [kw for kw in REQUIRED_CASE_FIELDS if kw not in plain]
        if missing:
            details.append(f"{block['case_id']} 缺字段: {'、'.join(missing)}")
        else:
            complete += 1
    score = complete / len(blocks)
    return RuleResult("R03", "13列团队字段齐全", score >= 1.0, score, weight=1, details=details)


def _check_r04(blocks: list[dict]) -> RuleResult:
    if not blocks:
        return RuleResult("R04", "预期结果含机器断言", False, 0.0, weight=2, details=["无用例块可校验"])
    details: list[str] = []
    hits = 0
    for block in blocks:
        seg = _segment(block["text"], "预期结果")
        if seg and _has_assertion(seg):
            hits += 1
        else:
            details.append(f"{block['case_id']} 预期结果无任何机器可判定断言")
    score = hits / len(blocks)
    return RuleResult("R04", "预期结果含机器断言", score >= 1.0, score, weight=2, details=details)


def _check_r05(blocks: list[dict]) -> RuleResult:
    if not blocks:
        return RuleResult("R05", "预期结果无模糊词", False, 0.0, weight=2, details=["无用例块可校验"])
    details: list[str] = []
    bad = 0
    for block in blocks:
        seg = _segment(block["text"], "预期结果")
        for pat in VAGUE_PATTERNS:
            for m in pat.finditer(seg):
                details.append(f"{block['case_id']} 模糊表述: \"{m.group(0).strip()}\"")
                break
        if any(p.search(seg) for p in VAGUE_PATTERNS):
            bad += 1
    score = 1.0 - bad / len(blocks)
    return RuleResult("R05", "预期结果无模糊词", bad == 0, max(score, 0.0), weight=2, details=details)


def _check_r06(blocks: list[dict]) -> RuleResult:
    if not blocks:
        return RuleResult("R06", "测试数据为具体值", False, 0.0, weight=2, details=["无用例块可校验"])
    details: list[str] = []
    bad = 0
    for block in blocks:
        seg = _segment(block["text"], "测试数据")
        for pat in PLACEHOLDER_PATTERNS:
            if pat.search(seg):
                details.append(f"{block['case_id']} 测试数据含占位描述: \"{pat.pattern}\"")
                bad += 1
                break
    score = 1.0 - bad / len(blocks)
    return RuleResult("R06", "测试数据为具体值", bad == 0, max(score, 0.0), weight=2, details=details)


def _check_r07(blocks: list[dict]) -> RuleResult:
    if not blocks:
        return RuleResult("R07", "每条用例回挂REQ", False, 0.0, weight=2, details=["无用例块可校验"])
    details: list[str] = []
    hits = 0
    for block in blocks:
        if _REQ_ID_RE.search(block["text"]):
            hits += 1
        else:
            details.append(f"{block['case_id']} 块内未回挂任何 REQ- 编号(疑似需求外臆造)")
    score = hits / len(blocks)
    return RuleResult("R07", "每条用例回挂REQ", score >= 1.0, score, weight=2, details=details)


def _check_r08(blocks: list[dict]) -> RuleResult:
    if not blocks:
        return RuleResult("R08", "无弱断言", False, 0.0, weight=1, details=["无用例块可校验"])
    # 弱断言 = 有笼统成功信号,且没有任何"除状态码外"的强断言标记
    strong_markers = [
        m for m in ASSERTION_MARKERS
        if not any(tok in m.pattern for tok in ("状态码", "HTTP", "返回码", "响应码", "错误|状态码"))
    ]
    details: list[str] = []
    weak = 0
    for block in blocks:
        seg = _segment(block["text"], "预期结果")
        if not seg:
            continue
        has_weak_signal = bool(WEAK_SIGNAL_RE.search(seg))
        has_strong = any(m.search(seg) for m in strong_markers)
        if has_weak_signal and not has_strong:
            weak += 1
            details.append(f"{case_id_of(block)} 仅含笼统成功信号(弱断言),缺业务字段/数据层验证")
    score = 1.0 - weak / len(blocks)
    return RuleResult("R08", "无弱断言", weak == 0, max(score, 0.0), weight=1, details=details)


def case_id_of(block: dict) -> str:
    return block.get("case_id", "未知用例")


def _check_r09(blocks: list[dict]) -> RuleResult:
    if not blocks:
        return RuleResult("R09", "优先级P0-P3标注", False, 0.0, weight=1, details=["无用例块可校验"])
    details: list[str] = []
    hits = 0
    for block in blocks:
        seg = _segment(block["text"], "优先级") or _strip_md(block["text"])[:400]
        if _PRIORITY_RE.search(seg):
            hits += 1
        else:
            details.append(f"{block['case_id']} 未标注 P0-P3 优先级")
    score = hits / len(blocks)
    return RuleResult("R09", "优先级P0-P3标注", score >= 1.0, score, weight=1, details=details)


def _check_r10(text: str) -> RuleResult | None:
    """仅当产物含评审段时适用;否则返回 None(从总分中剔除)。"""
    if not any(kw in text for kw in REVIEW_KEYWORDS):
        return None
    missing = [kw for kw in REVIEW_REQUIRED if kw not in text]
    ok = not missing
    return RuleResult("R10", "评审报告四维齐全", ok, 1.0 if ok else 0.0, weight=1,
                      details=[] if ok else [f"评审段缺: {'、'.join(missing)}"])


# ---------- 顶部入口 ----------

def evaluate_testcase_output(
    text: str,
    must_mention_keywords: list[str] | None = None,
) -> DeterministicReport:
    """对一段用例生成产物(markdown/text)执行全部确定性规则。

    Args:
        text: 产物全文。
        must_mention_keywords: 需求侧必须被产物提及的关键词(防反向幻觉的召回检查),
            来自 golden case;不传则跳过该指标。

    Returns:
        DeterministicReport: score 0..1, verdict PASS/WARN/FAIL。
    """
    blocks = _extract_case_blocks(text)
    rules: list[RuleResult] = [
        _check_r01(text),
        _check_r02(blocks),
        _check_r03(blocks),
        _check_r04(blocks),
        _check_r05(blocks),
        _check_r06(blocks),
        _check_r07(blocks),
        _check_r08(blocks),
        _check_r09(blocks),
    ]
    r10 = _check_r10(text)
    if r10 is not None:
        rules.append(r10)

    total_w = sum(r.weight for r in rules)
    score = sum(r.score * r.weight for r in rules) / total_w if total_w else 0.0

    keyword_coverage: float | None = None
    if must_mention_keywords:
        mentioned = [kw for kw in must_mention_keywords if kw in text]
        keyword_coverage = len(mentioned) / len(must_mention_keywords)
        # 关键词召回不足时按 50% 权重并入总分(信息性,避免一刀切)
        score = (score * 0.5) + (keyword_coverage * 0.5)

    verdict = "PASS" if score >= 0.9 else ("WARN" if score >= 0.75 else "FAIL")
    return DeterministicReport(score=score, verdict=verdict, rules=rules, keyword_coverage=keyword_coverage)


def load_golden_cases(golden_dir: Path | str) -> list[dict]:
    """从 golden_cases 目录加载所有 *.json 用例定义。"""
    root = Path(golden_dir)
    cases: list[dict] = []
    for path in sorted(root.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        data["_path"] = str(path)
        cases.append(data)
    return cases


# ---------- testcase_pipeline 流水线单条用例的轻量门禁 ----------

_PIPELINE_STRONG_MARKERS = [
    m for m in ASSERTION_MARKERS
    if not any(tok in m.pattern for tok in ("状态码", "HTTP", "返回码", "响应码", "错误|状态码"))
]


def evaluate_pipeline_case(expected_result: str | None, test_data: str | None) -> list[str]:
    """对 testcase_pipeline 产出的单条结构化用例做确定性快检。

    流水线的结构完整性由 _CaseOut Pydantic schema 保证(优先级 Literal、steps 2-10 步等),
    可追溯性由 source_quotes 验证(_verify_source_quotes)保证——两者不重复检查。
    本函数只查 schema 管不住的"内容质量":模糊词、弱断言、占位数据。

    Returns:
        问题描述列表(空列表 = 通过)。
    """
    issues: list[str] = []
    expected = (expected_result or "").strip()
    data = (test_data or "").strip()

    if expected:
        for pat in VAGUE_PATTERNS:
            hit = pat.search(expected)
            if hit:
                issues.append(f"预期结果含模糊表述: \"{hit.group(0).strip()}\"")
        has_weak_signal = bool(WEAK_SIGNAL_RE.search(expected))
        has_strong = any(m.search(expected) for m in _PIPELINE_STRONG_MARKERS)
        if has_weak_signal and not has_strong:
            issues.append("预期结果仅含笼统成功信号(弱断言),缺业务字段值/数据层验证")
        if not _has_assertion(expected):
            issues.append("预期结果无任何机器可判定断言")
    if data:
        for pat in PLACEHOLDER_PATTERNS:
            if pat.search(data):
                issues.append(f"测试数据含占位描述: \"{pat.pattern}\"")
                break
    return issues


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="测试用例产物确定性质量校验")
    parser.add_argument("artifact", help="待校验的产物文件(.md/.txt)或目录")
    parser.add_argument("--keywords", default=None, help="逗号分隔的需求关键词(可选)")
    parser.add_argument("--min", type=float, default=0.9, dest="min_score", help="通过阈值,默认0.9")
    parser.add_argument("--json", action="store_true", dest="as_json", help="以 JSON 输出报告")
    args = parser.parse_args(argv)

    target = Path(args.artifact)
    files = sorted(target.glob("*.md")) + sorted(target.glob("*.txt")) if target.is_dir() else [target]
    keywords = [k.strip() for k in args.keywords.split(",") if k.strip()] if args.keywords else None

    exit_code = 0
    for file in files:
        if not file.is_file():
            print(f"SKIP: 文件不存在 {file}")
            exit_code = 1
            continue
        report = evaluate_testcase_output(file.read_text(encoding="utf-8", errors="replace"), keywords)
        if args.as_json:
            print(json.dumps({"file": str(file), **report.to_dict()}, ensure_ascii=False, indent=2))
        else:
            print(f"\n===== {file.name} → {report.verdict} (score={report.score:.2f}) =====")
            for rule in report.rules:
                mark = "PASS" if rule.passed else "FAIL"
                print(f"  [{mark}] {rule.rule_id} {rule.name} (w={rule.weight}, score={rule.score:.2f})")
                for detail in rule.details[:5]:
                    print(f"        - {detail}")
            if report.keyword_coverage is not None:
                print(f"  [INFO] 需求关键词召回: {report.keyword_coverage:.0%}")
        if report.score < args.min_score:
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())

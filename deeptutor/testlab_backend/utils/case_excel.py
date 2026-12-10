"""团队用例 Excel 模板的唯一落盘实现。

14 列固定表头与列写入规则取自团队在用用例库,API 导出、Agent 工具、CSV 导出
全部复用本模块,避免多份实现走样。
"""

from __future__ import annotations

import csv
import io
from typing import Any, Iterable

CASE_EXCEL_HEADERS = [
    "用例编号", "所属模块", "二级菜单", "功能点", "用例类型", "优先级",
    "测试目的", "前置条件", "测试步骤", "预期结果", "测试数据",
    "关联接口/依赖", "备注", "执行结果",
]

# 列宽(Excel 字符宽),取自团队模板 管理后台/账户管理 两张表
CASE_EXCEL_WIDTHS = [12, 12, 12, 22, 12, 8, 23, 30, 39, 45, 33, 24, 16, 21]

CASE_CATEGORY_LABELS = {
    "functional": "功能", "ui": "界面", "api": "接口",
    "performance": "性能", "security": "安全",
}
CASE_TYPE_LABELS = {
    "functional": "正常", "ui": "界面", "boundary": "边界", "exception": "异常",
    "realtime": "实时性", "permission": "权限", "security": "安全",
    "api": "接口", "performance": "性能", "scenario": "场景",
}

_HEADER_FILL = "17365D"
_HEADER_FONT_SIZE = 10


def case_type_label(category: str | None, case_type: str | None) -> str:
    """拼「大类/子类型」:功能/正常、功能/实时性、接口/边界;同类不重复。

    外部直接给了组合值(如"功能/正常")时原样保留,不再二次拼接。
    """
    raw_type = (case_type or "").strip()
    if "/" in raw_type:
        return raw_type
    cat = CASE_CATEGORY_LABELS.get((category or "").strip(), (category or "").strip())
    sub = CASE_TYPE_LABELS.get(raw_type, raw_type)
    if cat and sub and cat != sub:
        return f"{cat}/{sub}"
    return cat or sub


def format_steps(steps: Iterable[dict[str, Any]] | None) -> str:
    """步骤写成「1.动作」换行,序号后不留空格(对齐团队模板)。"""
    lines: list[str] = []
    for index, step in enumerate(steps or []):
        if not isinstance(step, dict):
            continue
        seq = step.get("step", step.get("seq", index + 1))
        action = str(step.get("action") or "").strip()
        if not action:
            continue
        lines.append(f"{seq}.{action}")
    return "\n".join(lines)


def build_case_rows(cases: Iterable[dict[str, Any]]) -> list[list[str]]:
    """把用例字典序列转成 14 列数据行(不含表头)。"""
    rows: list[list[str]] = []
    for index, case in enumerate(cases):
        rows.append([
            str(case.get("case_no") or "").strip(),
            str(case.get("module") or "").strip(),
            str(case.get("sub_module") or "").strip(),
            str(case.get("feature_point") or "").strip(),
            case_type_label(case.get("test_category"), case.get("case_type")),
            str(case.get("priority") or "").strip(),
            str(case.get("title") or "").strip(),
            str(case.get("preconditions") or "").strip(),
            format_steps(case.get("steps")),
            str(case.get("expected_result") or "").strip(),
            str(case.get("test_data") or "").strip(),
            str(case.get("related_interface") or "").strip(),
            str(case.get("remarks") or "").strip(),
            # 执行结果:生成阶段一律留空,执行后人工回填
            str(case.get("execution_result") or "").strip(),
        ])
    return rows


def write_xlsx(cases: Iterable[dict[str, Any]], target, sheet_title: str = "测试用例") -> None:
    """写入 xlsx:target 可以是路径或二进制流。"""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    if sheet is None:
        raise RuntimeError("无法创建工作表")
    sheet.title = sheet_title

    sheet.append(CASE_EXCEL_HEADERS)
    for column_index, header in enumerate(CASE_EXCEL_HEADERS, start=1):
        cell = sheet.cell(row=1, column=column_index)
        cell.fill = PatternFill(start_color=_HEADER_FILL, end_color=_HEADER_FILL, fill_type="solid")
        cell.font = Font(color="FFFFFF", bold=True, size=_HEADER_FONT_SIZE)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        sheet.column_dimensions[get_column_letter(column_index)].width = CASE_EXCEL_WIDTHS[column_index - 1]

    wrap = Alignment(vertical="top", wrap_text=True)
    for values in build_case_rows(cases):
        sheet.append(values)
        row_index = sheet.max_row
        for column_index in range(1, len(CASE_EXCEL_HEADERS) + 1):
            sheet.cell(row=row_index, column=column_index).alignment = wrap

    sheet.row_dimensions[1].height = 24
    if isinstance(target, (str, bytes)) or hasattr(target, "__fspath__"):
        workbook.save(str(target))
    else:
        workbook.save(target)


def write_csv(cases: Iterable[dict[str, Any]]) -> str:
    """返回带 BOM 的 CSV 文本(Excel 中文不乱码)。"""
    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(CASE_EXCEL_HEADERS)
    writer.writerows(build_case_rows(cases))
    return buffer.getvalue()

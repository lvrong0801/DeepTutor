"""测试用例 Excel / CSV 导出工具

导出格式与团队 Excel 用例模板一致(14 列固定表头),落盘实现复用
``deeptutor.testlab_backend.utils.case_excel``,与平台「用例库 → 导出」保持同一套格式。
"""


from pathlib import Path
from typing import Any

from langchain.tools import tool

from deeptutor.testlab_backend.utils import case_excel


def _first(case: dict[str, Any], *keys: str) -> Any:
    """按候选键取值(兼容中英文键名)。"""
    for key in keys:
        if case.get(key) not in (None, ""):
            return case.get(key)
    return ""


def _as_text(value: Any) -> str:
    """列表/字典统一转成多行文本;字符串原样返回。"""
    if value in (None, ""):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        return "\n".join(
            f"{index}.{key}:{val}" for index, (key, val) in enumerate(value.items(), start=1)
        )
    if isinstance(value, (list, tuple)):
        lines: list[str] = []
        for index, item in enumerate(value, start=1):
            if isinstance(item, dict):
                text = item.get("text") or item.get("content") or item.get("action") or ""
                lines.append(f"{index}.{str(text).strip()}")
            else:
                lines.append(f"{index}.{str(item).strip()}")
        return "\n".join(lines)
    return str(value).strip()


def _as_steps(value: Any) -> list[dict[str, Any]]:
    """把多种步骤写法统一成 [{step, action}]。"""
    if not value:
        return []
    if isinstance(value, str):
        return [
            {"step": index, "action": line.strip().lstrip("0123456789.、 ") or line.strip()}
            for index, line in enumerate(value.splitlines(), start=1)
            if line.strip()
        ]
    steps: list[dict[str, Any]] = []
    for index, item in enumerate(value, start=1):
        if isinstance(item, dict):
            action = (
                item.get("action") or item.get("操作描述") or item.get("描述") or item.get("step") or ""
            )
            steps.append({
                "step": item.get("seq") or item.get("step_no") or index,
                "action": str(action).strip(),
                "expected": item.get("expected") or item.get("预期") or "",
            })
        else:
            steps.append({"step": index, "action": str(item).strip()})
    return steps


def _normalize(case: dict[str, Any]) -> dict[str, Any]:
    """把外部用例字典映射成 14 列模板字段。"""
    return {
        "case_no": _as_text(_first(case, "case_no", "id", "用例编号")),
        "module": _as_text(_first(case, "module", "所属模块")),
        "sub_module": _as_text(_first(case, "sub_module", "二级菜单")),
        "feature_point": _as_text(_first(case, "feature_point", "功能点")),
        "test_category": _as_text(_first(case, "test_category", "用例大类")),
        "case_type": _as_text(_first(case, "case_type", "type", "用例类型")),
        "priority": _as_text(_first(case, "priority", "优先级")),
        "title": _as_text(_first(case, "title", "测试目的", "用例标题")),
        "preconditions": _as_text(_first(case, "preconditions", "前置条件")),
        "steps": _as_steps(_first(case, "steps", "测试步骤")),
        "expected_result": _as_text(
            _first(case, "expected_result", "expected_results", "预期结果")
        ),
        "test_data": _as_text(_first(case, "test_data", "测试数据")),
        "related_interface": _as_text(_first(case, "related_interface", "关联接口/依赖")),
        "remarks": _as_text(_first(case, "remarks", "备注")),
        "execution_result": _as_text(_first(case, "execution_result", "执行结果")),
    }


@tool
def export_test_cases_to_excel(
    test_cases: list[dict[str, Any]],
    output_path: str | Path,
    sheet_name: str = "测试用例",
) -> str:
    """
    将测试用例列表导出为 Excel 文件(团队用例模板 14 列)。

    支持的测试用例字段(中英文键名均可):
      - case_no / id / 用例编号        → TC-模块缩写-三位序号
      - module / 所属模块
      - sub_module / 二级菜单
      - feature_point / 功能点
      - test_category / 用例大类 + case_type / type / 用例类型 → 显示「大类/子类型」
      - priority / 优先级
      - title / 测试目的 / 用例标题
      - preconditions / 前置条件
      - steps / 测试步骤(对象数组,含 action/expected,或字符串按行拆分)
      - expected_result / expected_results / 预期结果
      - test_data / 测试数据
      - related_interface / 关联接口/依赖
      - remarks / 备注
      - execution_result / 执行结果(生成阶段留空)

    表头 14 列固定顺序:用例编号、所属模块、二级菜单、功能点、用例类型、优先级、
    测试目的、前置条件、测试步骤、预期结果、测试数据、关联接口/依赖、备注、执行结果。

    Args:
        test_cases: 测试用例字典列表,每个字典描述一条用例。
        output_path: 导出的 Excel 文件路径(支持 str 或 Path)。
        sheet_name: 工作表名称,默认为 "测试用例"。

    Returns:
        导出文件的绝对路径字符串。
    """
    if not test_cases:
        raise ValueError("测试用例列表为空,无法导出 Excel。")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    case_excel.write_xlsx([_normalize(case) for case in test_cases], output_path, sheet_title=sheet_name)
    return str(output_path.resolve())


@tool
def export_test_cases_to_csv(
    test_cases: list[dict[str, Any]],
    output_path: str,
) -> str:
    """
    将测试用例列表导出为 CSV 文件(UTF-8 BOM,兼容 Excel 直接打开)。

    列与 Excel 导出一致(团队用例模板 14 列),字段映射同上。

    Args:
        test_cases: 测试用例字典列表。
        output_path: 导出文件路径(.csv)。

    Returns:
        导出文件的绝对路径字符串。
    """
    if not test_cases:
        raise ValueError("测试用例列表为空,无法导出 CSV。")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    # write_csv 用 openpyxl 之外的纯文本实现,这里直接写文件避免流式细节差异
    from deeptutor.testlab_backend.utils.case_excel import build_case_rows

    import csv

    with open(str(output_path), "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(case_excel.CASE_EXCEL_HEADERS)
        writer.writerows(build_case_rows(_normalize(case) for case in test_cases))

    return str(output_path.resolve())

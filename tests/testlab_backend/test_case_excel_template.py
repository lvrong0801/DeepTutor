"""用例模板 14 列与编号规则回归。

锁定团队 Excel 用例表:表头顺序、用例类型组合值、步骤写法、编号 TC-模块缩写-序号。
"""

from __future__ import annotations

import io

import openpyxl
import pytest

from deeptutor.testlab_backend.services import testcase_pipeline as pipeline
from deeptutor.testlab_backend.utils import case_excel


def _case(**overrides):
    base = {
        "case_no": "TC-GLHT-005",
        "module": "管理后台",
        "sub_module": "用户管理",
        "feature_point": "用户管理模块功能",
        "test_category": "functional",
        "case_type": "functional",
        "priority": "P0",
        "title": "验证添加平台管理员",
        "preconditions": "1.超级管理员登录",
        "steps": [
            {"step": 1, "action": "点击运营后台", "expected": "进入运营后台"},
            {"step": 2, "action": "点击用户管理", "expected": "打开用户管理页"},
        ],
        "expected_result": "显示平台管理员创建成功，并且可以登录成功",
        "test_data": "1.角色选择平台管理员\n2.登录用户名:test-1",
        "related_interface": "用户管理接口、RBAC",
        "remarks": "",
    }
    base.update(overrides)
    return base


def test_headers_are_14_columns_in_team_order():
    assert case_excel.CASE_EXCEL_HEADERS == [
        "用例编号", "所属模块", "二级菜单", "功能点", "用例类型", "优先级",
        "测试目的", "前置条件", "测试步骤", "预期结果", "测试数据",
        "关联接口/依赖", "备注", "执行结果",
    ]
    assert len(case_excel.CASE_EXCEL_WIDTHS) == 14


@pytest.mark.parametrize(
    ("category", "case_type", "expected"),
    [
        ("functional", "functional", "功能/正常"),
        ("functional", "realtime", "功能/实时性"),
        ("functional", "permission", "功能/权限"),
        ("functional", "boundary", "功能/边界"),
        ("functional", "ui", "功能/界面"),
        ("functional", "security", "功能/安全"),
        ("api", "boundary", "接口/边界"),
        ("performance", "functional", "性能/正常"),
        ("functional", "功能/异常", "功能/异常"),
    ],
)
def test_case_type_label_composition(category, case_type, expected):
    assert case_excel.case_type_label(category, case_type) == expected


def test_steps_numbering_has_no_space_after_dot():
    text = case_excel.format_steps(_case()["steps"])
    assert text == "1.点击运营后台\n2.点击用户管理"


def test_row_mapping_matches_each_column():
    row = case_excel.build_case_rows([_case(execution_result="")])[0]
    assert len(row) == 14
    assert row[0] == "TC-GLHT-005"
    assert row[1] == "管理后台"
    assert row[2] == "用户管理"
    assert row[3] == "用户管理模块功能"
    assert row[4] == "功能/正常"
    assert row[5] == "P0"
    assert row[6] == "验证添加平台管理员"
    assert row[7] == "1.超级管理员登录"
    assert row[8] == "1.点击运营后台\n2.点击用户管理"
    assert row[9].startswith("显示平台管理员创建成功")
    assert row[10].startswith("1.角色选择平台管理员")
    assert row[11] == "用户管理接口、RBAC"
    assert row[12] == ""
    # 执行结果:生成阶段必须留空,不能预设"通过"
    assert row[13] == ""


def test_remarks_keep_product_questions_only():
    row = case_excel.build_case_rows([
        _case(remarks="admin 允许改密码吗?", design_methods=["场景法"], requirement_ref="REQ-1")
    ])[0]
    assert row[12] == "admin 允许改密码吗?"


def test_xlsx_header_style_and_single_sheet():
    buffer = io.BytesIO()
    case_excel.write_xlsx([_case()], buffer)
    buffer.seek(0)
    workbook = openpyxl.load_workbook(buffer)
    assert workbook.sheetnames == ["测试用例"]
    sheet = workbook.active
    assert [cell.value for cell in sheet[1]] == case_excel.CASE_EXCEL_HEADERS
    assert sheet.cell(row=1, column=1).fill.start_color.rgb.endswith("17365D")
    assert sheet.cell(row=1, column=1).font.bold is True
    assert sheet.max_row == 2
    assert sheet.cell(row=2, column=5).value == "功能/正常"
    assert sheet.cell(row=2, column=14).value in (None, "")


def test_csv_has_bom_and_14_columns():
    text = case_excel.write_csv([_case()])
    assert text.startswith("\ufeff")
    first_line = text.lstrip("\ufeff").splitlines()[0]
    assert first_line.split(",") == case_excel.CASE_EXCEL_HEADERS


def test_module_abbr_reused_and_sequence_continues():
    abbrs, seqs = {"管理后台": "GLHT", "账户管理": "ZHGL"}, {"管理后台": 12}
    assert pipeline._next_case_no("管理后台", "MM", abbrs, seqs) == "TC-GLHT-013"
    assert pipeline._next_case_no("账户管理", None, abbrs, seqs) == "TC-ZHGL-001"


def test_module_abbr_from_model_then_fallback():
    abbrs, seqs = {}, {}
    assert pipeline._next_case_no("管理后台", "glht", abbrs, seqs) == "TC-GLHT-001"
    # 模型给的缩写非法(超长/含数字)→ 走兜底,同一模块结果稳定
    assert pipeline._next_case_no("模型广场", "MGC123", abbrs, seqs) == "TC-MOD" + pipeline._fallback_module_abbr("模型广场")[3] + "-001"
    first = abbrs["模型广场"]
    assert pipeline._next_case_no("模型广场", "XYZ", abbrs, seqs) == f"TC-{first}-002"


def test_fallback_abbr_uses_ascii_when_present():
    assert pipeline._fallback_module_abbr("API Key") == "APIK"
    assert pipeline._fallback_module_abbr("管理后台").startswith("MOD")


def test_case_no_matches_team_pattern():
    abbrs, seqs = {}, {}
    case_no = pipeline._next_case_no("管理后台", "GLHT", abbrs, seqs)
    assert pipeline._CASE_NO_RE.match(case_no)


def test_types_hint_speaks_team_labels():
    hint = pipeline._types_hint(["functional", "boundary", "realtime", "permission", "api"], None)
    assert hint == "用例类型需覆盖:功能/正常,功能/边界,功能/实时性,功能/权限,接口/正常"
    counted = pipeline._types_hint([], {"functional": 6, "realtime": 2})
    assert counted == "各类型目标数量:功能/正常=6个,功能/实时性=2个"

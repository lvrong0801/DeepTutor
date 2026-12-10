"""解析覆盖度契约:能不能完整读出内容,必须如实回传到接口。

覆盖点:
- DOCX 页眉页脚/表格/标题层级
- XLSX 只有公式无缓存值时不能整 sheet 丢空
- PDF 文本层可用时不调用视觉模型;扫描页才回退视觉
- 超长截断必须带 total_chars 与说明
"""
import asyncio
import io

import pytest

from deeptutor.testlab_backend.utils import file_parser


def _docx_bytes() -> bytes:
    import docx

    document = docx.Document()
    document.add_heading("登录需求", level=1)
    document.add_paragraph("用户可以用账号密码登录。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "字段"
    table.cell(0, 1).text = "是否必填"
    table.cell(1, 0).text = "账号"
    table.cell(1, 1).text = "是"
    section = document.sections[0]
    section.header.paragraphs[0].text = "需求评审稿 v1.2"
    section.footer.paragraphs[0].text = "内部资料，禁止外传"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _xlsx_formula_only() -> bytes:
    import openpyxl

    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "汇总"
    sheet["A1"] = "订单数"
    sheet["B1"] = "=SUM(C1:C3)"
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_docx_keeps_heading_table_and_header_footer():
    result = asyncio.run(file_parser.extract_text_from_upload("需求.docx", _docx_bytes()))
    text = result["text"]
    assert "# 登录需求" in text
    assert "用户可以用账号密码登录。" in text
    assert "字段 | 是否必填" in text
    assert "需求评审稿 v1.2" in text
    assert "内部资料，禁止外传" in text
    assert result["parser"] == "python-docx"
    assert any("Word 结构" in note for note in result["notes"])


def test_xlsx_formula_without_cached_value_falls_back_to_formula_text():
    result = asyncio.run(file_parser.extract_text_from_upload("汇总.xlsx", _xlsx_formula_only()))
    assert "## Sheet: 汇总" in result["text"]
    assert "订单数" in result["text"]
    assert "SUM" in result["text"]  # 公式文本保留,而不是整行丢失
    assert any("公式" in note for note in result["notes"])


def test_pdf_with_text_layer_never_calls_vision(monkeypatch):
    import fitz

    document = fitz.open()
    for index in range(2):
        page = document.new_page()
        page.insert_text((72, 72), f"Page {index + 1} acceptance criteria: login must reject wrong password")
    raw = document.tobytes()
    document.close()

    async def _boom(raw_bytes, pages):
        raise AssertionError("有文本层时不应调用视觉模型")

    monkeypatch.setattr(file_parser, "_transcribe_pages", _boom)
    result = asyncio.run(file_parser.extract_text_from_upload("需求.pdf", raw, pdf_mode="auto"))
    assert result["pages"] == 2 and result["pages_read"] == 2
    assert result["parser"] == "pymupdf4llm"
    assert "acceptance criteria" in result["text"]


def test_pdf_scanned_pages_fall_back_to_vision(monkeypatch):
    import fitz

    document = fitz.open()
    document.new_page()  # 无文本层,等同扫描页
    raw = document.tobytes()
    document.close()
    calls = []

    async def _fake_vision(raw_bytes, pages):
        calls.append(list(pages))
        return {0: "扫描页:登录必须校验验证码"}

    monkeypatch.setattr(file_parser, "_transcribe_pages", _fake_vision)
    result = asyncio.run(file_parser.extract_text_from_upload("扫描.pdf", raw, pdf_mode="auto"))
    assert calls == [[0]]
    assert "登录必须校验验证码" in result["text"]
    assert result["parser"] == "pymupdf4llm+vision"
    assert any("扫描页" in note for note in result["notes"])


def test_long_text_truncation_reports_original_size():
    payload = ("需求条目 " * 200).encode("utf-8")
    result = asyncio.run(
        file_parser.extract_text_from_upload("长文档.txt", payload, max_text_chars=100)
    )
    assert result["truncated"] is True
    assert result["chars"] == len(result["text"]) > 100
    assert result["total_chars"] > 100
    assert any("原文" in note for note in result["notes"])


def test_partial_vision_failure_keeps_other_pages(monkeypatch):
    import fitz

    document = fitz.open()
    document.new_page()
    document.new_page()
    raw = document.tobytes()
    document.close()

    async def _partial(raw_bytes, pages):
        return {0: "第一页内容"}  # 第二页失败

    monkeypatch.setattr(file_parser, "_transcribe_pages", _partial)
    result = asyncio.run(file_parser.extract_text_from_upload("部分.pdf", raw, pdf_mode="vision"))
    assert "第一页内容" in result["text"]
    assert any("未识别成功" in note for note in result["notes"])
    assert result["pages"] == 2


def test_all_pages_timeout_raises_vision_timeout(monkeypatch):
    import fitz

    document = fitz.open()
    document.new_page()
    raw = document.tobytes()
    document.close()

    async def _timeout(raw_bytes, pages):
        raise file_parser.DocumentVisionTimeoutError()

    monkeypatch.setattr(file_parser, "_transcribe_pages", _timeout)
    with pytest.raises(file_parser.DocumentVisionTimeoutError):
        asyncio.run(file_parser.extract_text_from_upload("超时.pdf", raw, pdf_mode="vision"))

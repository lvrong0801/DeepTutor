"""
生成来源文件文本抽取。

支持:
- Word (.docx)        python-docx(段落/标题/表格/嵌套表格/合并单元格/文本框/页眉页脚/脚注)
- PDF (.pdf)          PyMuPDF 文本层 + pymupdf4llm(Markdown/表格);扫描页回退多模态视觉转写
- Excel (.xlsx)       openpyxl(公式无缓存值时回退公式文本)
- CSV / 纯文本 / Markdown / JSON / YAML
- 图片 (png/jpg/jpeg/webp/bmp/gif)  多模态视觉模型提炼文字与结构

解析结论统一带 coverage 信息(pages/pages_read/total_chars/truncated/notes),
让调用方能把"是否完整"如实展示给用户,而不是静默截断。
"""

import asyncio
import base64
import csv
import io
import logging
from typing import Any

from deeptutor.testlab_backend.utils.exceptions import BadRequestException

logger = logging.getLogger(__name__)

MAX_FILE_SIZE = 20 * 1024 * 1024  # 20MB
# 解析层只防病态大文件;真正给模型的预算由调用方(如用例设计 pipeline)另行控制。
MAX_TEXT_CHARS = 200_000
EXCEL_MAX_ROWS_PER_SHEET = 10_000

DOC_EXTS = {".docx"}
PDF_EXTS = {".pdf"}
EXCEL_EXTS = {".xlsx"}
CSV_EXTS = {".csv"}
TEXT_EXTS = {".txt", ".md", ".json", ".yaml", ".yml", ".xml", ".log"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}

IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".gif": "image/gif",
}

IMAGE_PROMPT = (
    "请将这张图片中的全部文字内容完整转写出来,并尽量保持原有的标题层级、"
    "列表与表格结构(表格用 Markdown 表示)。如果是流程图/架构图/界面截图,"
    "请额外用简洁文字描述其中的流程、组件关系与关键交互。"
    "只输出转写与描述文本本身,不要寒暄。"
)

# 文本层判定:一页文字少于该字符数视为"几乎没有可抽取文本"(多为扫描页)
PDF_TEXT_PAGE_MIN_CHARS = 40
# 视觉识别的页数上限:超出后明确告知只解析了前 N 页
PDF_VISION_MAX_PAGES = 60
PDF_VISION_DPI = 150
PDF_VISION_CONCURRENCY = 4
PDF_VISION_PAGE_TIMEOUT = 180

PDF_VISION_PAGE_PROMPT = (
    "这是一页接口/API 文档的扫描图。请将该页全部内容完整转写为 Markdown,要求:\n"
    "1. 保持原有标题层级(用 #/##/### 表示);\n"
    "2. 表格一律转成 Markdown 表格,不得省略任何行列;\n"
    "3. 接口条目必须完整保留:请求方法(GET/POST/PUT/DELETE/PATCH 等)、路径、"
    "参数名、参数位置(query/path/body/header)、类型、是否必填与说明;\n"
    "4. 示例 JSON/代码用代码围栏原样保留;\n"
    "5. 只输出该页转写内容本身,不要寒暄、不要评论。\n"
    "当前页码: 第 {page_no} 页"
)


def _decode_text(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _truncate(filename: str, text: str, limit: int = MAX_TEXT_CHARS) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    logger.info("上传文件文本超长截断: chars=%d limit=%d", len(text), limit)
    return text[:limit] + f"\n\n…(原文过长已截断,原文共 {len(text)} 字符)", True


# ---------------------------------------------------------------- Word (.docx)

def _heading_level(style_name: str) -> int | None:
    """`Heading 1` / `标题 1` / `1` … → 层级;非标题返回 None。"""
    style = (style_name or "").strip()
    if not style:
        return None
    lowered = style.lower()
    if not (lowered.startswith("heading") or style.startswith("标题")):
        return None
    digits = ""
    for char in reversed(style):
        if char.isdigit():
            digits = char + digits
        elif digits:
            break
    try:
        return max(1, min(int(digits), 6))
    except ValueError:
        return 2


def _table_lines(table, depth: int = 0) -> list[str]:
    """表格 → 竖线行;合并单元格去重,嵌套表格递归,不丢字。"""
    lines: list[str] = []
    for row in table.rows:
        cells: list[str] = []
        seen: set[int] = set()
        for cell in row.cells:
            tc_id = id(cell._tc)
            if tc_id in seen:  # 横向合并:同一 tc 会重复出现
                continue
            seen.add(tc_id)
            text = "\n".join(p.text.strip() for p in cell.paragraphs).strip()
            nested: list[str] = []
            try:
                for inner in cell.tables:
                    nested.extend(_table_lines(inner, depth + 1))
            except Exception:  # 结构异常时保留已取到的文本
                pass
            if nested:
                text = "\n".join([chunk for chunk in [text, *nested] if chunk]).strip()
            cells.append(text)
        # 纵向合并会把同一文本推到后续行;保留占位但不重复整块内容
        line = " | ".join(cells).rstrip()
        if line.strip(" |"):
            lines.append(("  " * depth) + line)
    return lines


def _paragraph_line(para) -> str:
    text = para.text.strip()
    if not text:
        return ""
    try:
        level = _heading_level(para.style.name if para.style else "")
    except Exception:
        level = None
    return f"{'#' * level} {text}" if level else text


def _node_texts(node) -> list[str]:
    return [
        child.text.strip()
        for child in node.iter()
        if child.tag.endswith("}t") and child.text and child.text.strip()
    ]


def _extract_docx(raw: bytes) -> tuple[str, dict]:
    """按文档顺序抽取段落与表格,并补页眉页脚/文本框/脚注。"""
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(io.BytesIO(raw))
    parts: list[str] = []
    counts = {"paragraph": 0, "table": 0, "textbox": 0, "header": 0, "footnote": 0}

    for child in document.element.body.iterchildren():
        if child.tag.endswith("}p"):
            line = _paragraph_line(Paragraph(child, document))
            if line:
                parts.append(line)
                counts["paragraph"] += 1
        elif child.tag.endswith("}tbl"):
            lines = _table_lines(Table(child, document))
            if lines:
                parts.extend(lines)
                counts["table"] += 1

    # 文本框(drawing 内的 txbxContent)不被 body 段落直接覆盖,单独补齐
    textbox_texts: list[str] = []
    for node in document.element.body.iter():
        if node.tag.endswith("}txbxContent"):
            joined = " ".join(_node_texts(node))
            if joined:
                textbox_texts.append(joined)
    if textbox_texts:
        counts["textbox"] = len(textbox_texts)
        parts.extend(["", "## 文本框内容", *textbox_texts])

    # 页眉/页脚:签字、版本、环境说明常写在这里,漏掉会导致需求缺失
    header_parts: list[str] = []
    try:
        for section in document.sections:
            for container in (section.header, section.footer,
                              section.first_page_header, section.first_page_footer):
                try:
                    for para in container.paragraphs:
                        line = para.text.strip()
                        if line:
                            header_parts.append(line)
                    for table in container.tables:
                        header_parts.extend(_table_lines(table))
                except Exception:
                    continue
    except Exception:
        header_parts = []
    if header_parts:
        counts["header"] = len(header_parts)
        parts.extend(["", "## 页眉页脚", *header_parts])

    # 脚注/尾注
    footnote_texts: list[str] = []
    try:
        from lxml import etree

        for part in document.part.package.iter_parts():
            if not str(getattr(part, "partname", "")).endswith(("footnotes.xml", "endnotes.xml")):
                continue
            root = etree.fromstring(part.blob)
            for item in root:
                joined = " ".join(_node_texts(item))
                if joined.strip():
                    footnote_texts.append(joined.strip())
    except Exception:
        footnote_texts = []
    if footnote_texts:
        counts["footnote"] = len(footnote_texts)
        parts.extend(["", "## 脚注/尾注", *footnote_texts])

    text = "\n".join(parts).strip()
    notes = [
        f"Word 结构:段落 {counts['paragraph']} / 表格 {counts['table']}"
        + (f" / 文本框 {counts['textbox']}" if counts["textbox"] else "")
        + (f" / 页眉页脚 {counts['header']}" if counts["header"] else "")
        + (f" / 脚注 {counts['footnote']}" if counts["footnote"] else "")
    ]
    return text, {"notes": notes, "parser": "python-docx"}


# -------------------------------------------------------------------- PDF

def _pdf_text_layer(raw: bytes) -> tuple[str, int, int]:
    """文本层抽取:返回 (markdown, 总页数, 有文本的页数)。"""
    import fitz
    import pymupdf4llm

    with fitz.open(stream=raw, filetype="pdf") as doc:
        total = doc.page_count
        pages_with_text = 0
        for index in range(total):
            try:
                page_text = doc.load_page(index).get_text("text").strip()
            except Exception:
                page_text = ""
            if len(page_text) >= PDF_TEXT_PAGE_MIN_CHARS:
                pages_with_text += 1
        markdown = ""
        if pages_with_text:
            try:
                markdown = str(pymupdf4llm.to_markdown(doc) or "").strip()
            except Exception as exc:  # 结构复杂时退回逐页纯文本
                logger.warning("pymupdf4llm 解析失败,退回逐页文本: %s", type(exc).__name__)
                chunks = []
                for index in range(total):
                    page_text = doc.load_page(index).get_text("text").strip()
                    if page_text:
                        chunks.append(f"### 第 {index + 1} 页\n\n{page_text}")
                markdown = "\n\n".join(chunks)
    return markdown, total, pages_with_text


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    return "".join(
        block.get("text", "") for block in content if isinstance(block, dict)
    ).strip()


class DocumentVisionTimeoutError(TimeoutError):
    """PDF 视觉识别超时；不包含图片、页面内容或模型原始响应。"""

    def __init__(self) -> None:
        super().__init__(
            "PDF 视觉识别超时。请稍后重试，或先提供可复制的 Word/Markdown 文档"
        )


async def _transcribe_pages(raw: bytes, page_numbers: list[int]) -> dict[int, str]:
    """把指定页渲染成图片交多模态模型转写,返回 {页码(0 基): 文本}。

    单页失败不牵连整份文档:失败的页在结果里缺失,由调用方标注为未识别。
    所有页都超时才抛 DocumentVisionTimeoutError(保持上层 504 语义)。
    """
    import fitz
    from langchain_core.messages import HumanMessage

    from deeptutor.testlab_backend.core.llms import get_document_image_model, is_model_timeout

    def _render() -> list[bytes]:
        with fitz.open(stream=raw, filetype="pdf") as doc:
            zoom = PDF_VISION_DPI / 72
            matrix = fitz.Matrix(zoom, zoom)
            return [
                doc.load_page(index).get_pixmap(matrix=matrix, alpha=False).tobytes("png")
                for index in page_numbers
            ]

    images = await asyncio.to_thread(_render)
    if not images:
        raise BadRequestException(message="PDF 无页面内容")

    model = get_document_image_model()
    semaphore = asyncio.Semaphore(PDF_VISION_CONCURRENCY)

    async def _one(index: int, png: bytes) -> tuple[int, str]:
        async with semaphore:
            data_uri = f"data:image/png;base64,{base64.b64encode(png).decode()}"
            message = HumanMessage(
                content=[
                    {"type": "text", "text": PDF_VISION_PAGE_PROMPT.format(page_no=index + 1)},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ]
            )
            try:
                response = await asyncio.wait_for(
                    model.ainvoke([message], timeout=PDF_VISION_PAGE_TIMEOUT),
                    timeout=PDF_VISION_PAGE_TIMEOUT,
                )
            except Exception as exc:
                logger.error(
                    "PDF 视觉页识别失败: page=%d error_type=%s", index + 1, type(exc).__name__,
                )
                raise
            return index, _content_to_text(response.content)

    results = await asyncio.gather(
        *(_one(index, png) for index, png in zip(page_numbers, images)),
        return_exceptions=True,
    )
    texts: dict[int, str] = {}
    failures: list[tuple[int, BaseException]] = []
    for index, result in zip(page_numbers, results):
        if isinstance(result, BaseException):
            failures.append((index, result))
        elif result[1]:
            texts[result[0]] = result[1]

    if failures and not texts:
        first = failures[0][1]
        if isinstance(first, (asyncio.TimeoutError, TimeoutError)) or is_model_timeout(first):
            raise DocumentVisionTimeoutError() from first
        raise first
    if failures:
        logger.warning("PDF 视觉识别部分页失败: %d/%d 页", len(failures), len(page_numbers))
    return texts


async def _extract_pdf_vision(raw: bytes, filename: str) -> tuple[str, dict]:
    """整篇逐页视觉识别(显式 vision 模式,用于确认是扫描件的场景)。"""
    import fitz

    with fitz.open(stream=raw, filetype="pdf") as doc:
        total_pages = doc.page_count
    page_numbers = list(range(min(total_pages, PDF_VISION_MAX_PAGES)))
    logger.info("PDF 视觉识别开始: 总 %d 页,识别 %d 页", total_pages, len(page_numbers))
    texts = await _transcribe_pages(raw, page_numbers)
    logger.info("PDF 视觉识别完成: 成功 %d 页", len(texts))

    parts: list[str] = []
    notes: list[str] = []
    if total_pages > len(page_numbers):
        notes.append(f"PDF 共 {total_pages} 页,视觉识别前 {len(page_numbers)} 页")
    missing = [index + 1 for index in page_numbers if index not in texts]
    if missing:
        notes.append(f"第 {'、'.join(map(str, missing[:10]))} 页未识别成功")
    parts.extend(f"### 第 {index + 1} 页\n\n{texts[index]}" for index in page_numbers if index in texts)
    meta = {
        "pages": total_pages,
        "pages_read": len(page_numbers),
        "notes": notes,
        "parser": "pdf-vision",
    }
    return "\n\n".join(parts).strip(), meta


async def _extract_pdf_auto(raw: bytes, filename: str) -> tuple[str, dict]:
    """文本层优先:有可复制文本就用结构化抽取,只有扫描页才走视觉。"""
    try:
        markdown, total_pages, pages_with_text = await asyncio.to_thread(_pdf_text_layer, raw)
    except Exception as exc:
        logger.warning("PDF 文本层抽取失败,转视觉识别: %s", type(exc).__name__)
        return await _extract_pdf_vision(raw, filename)

    notes: list[str] = []
    # 文本层覆盖足够(≥60% 页且有实质字数)时完全不需要视觉模型
    enough = total_pages > 0 and pages_with_text >= max(1, int(total_pages * 0.6))
    if enough and len(markdown) >= pages_with_text * PDF_TEXT_PAGE_MIN_CHARS:
        notes.append(f"PDF 文本层: {pages_with_text}/{total_pages} 页")
        return markdown, {
            "pages": total_pages, "pages_read": total_pages,
            "notes": notes, "parser": "pymupdf4llm",
        }

    # 混合文档:逐页判断,只对没有文本层的页做视觉识别
    try:
        import fitz

        with fitz.open(stream=raw, filetype="pdf") as doc:
            total_pages = doc.page_count
            scan_pages = [
                index for index in range(min(total_pages, PDF_VISION_MAX_PAGES))
                if len(doc.load_page(index).get_text("text").strip()) < PDF_TEXT_PAGE_MIN_CHARS
            ]
    except Exception:
        scan_pages = []

    if not scan_pages:
        notes.append(f"PDF 文本层: {pages_with_text}/{total_pages} 页;其余页无文字内容")
        return markdown, {
            "pages": total_pages, "pages_read": total_pages,
            "notes": notes, "parser": "pymupdf4llm",
        }

    texts = await _transcribe_pages(raw, scan_pages)
    notes.append(
        f"PDF {total_pages} 页:文本层 {pages_with_text} 页 + 扫描页视觉识别 "
        f"{len(texts)}/{len(scan_pages)} 页"
    )
    missing = [index + 1 for index in scan_pages if index not in texts]
    if missing:
        notes.append(f"第 {'、'.join(map(str, missing[:10]))} 页(扫描件)未识别成功")
    vision_block = "\n\n".join(
        f"### 第 {index + 1} 页(扫描页视觉转写)\n\n{texts[index]}"
        for index in scan_pages if index in texts
    )
    combined = "\n\n".join(chunk for chunk in [markdown, vision_block] if chunk).strip()
    return combined, {
        "pages": total_pages,
        "pages_read": total_pages,
        "notes": notes,
        "parser": "pymupdf4llm+vision",
    }


# ------------------------------------------------------------------ Excel

def _sheet_matrix(sheet, limit: int) -> tuple[list[list[str]], bool]:
    """读取一个 sheet 为字符串矩阵;返回 (行, 是否因行数上限被截断)。"""
    rows: list[list[str]] = []
    truncated = False
    for idx, row in enumerate(sheet.iter_rows(values_only=True)):
        if idx >= limit:
            truncated = True
            break
        rows.append(["" if value is None else str(value) for value in row])
    return rows, truncated


def _xlsx_lines(raw: bytes, data_only: bool) -> tuple[list[str], dict, dict[str, list[list[str]]]]:
    """读取工作簿;返回 (行, 统计, 各 sheet 的矩阵)。"""
    import openpyxl

    workbook = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=data_only)
    parts: list[str] = []
    stats = {"sheets": 0, "rows": 0}
    matrices: dict[str, list[list[str]]] = {}
    try:
        for sheet in workbook.worksheets:
            stats["sheets"] += 1
            matrix, truncated = _sheet_matrix(sheet, EXCEL_MAX_ROWS_PER_SHEET)
            matrices[sheet.title] = matrix
            parts.append(f"## Sheet: {sheet.title}")
            written = 0
            for cells in matrix:
                if any(cell.strip() for cell in cells):
                    parts.append(" | ".join(cells).rstrip(" |"))
                    written += 1
            if truncated:
                parts.append(f"…(该 sheet 超过 {EXCEL_MAX_ROWS_PER_SHEET} 行,已略去剩余)")
            stats["rows"] += written
    finally:
        workbook.close()
    return parts, stats, matrices


def _extract_xlsx(raw: bytes) -> tuple[str, dict]:
    parts, stats, matrices = _xlsx_lines(raw, data_only=True)
    notes: list[str] = []
    has_gap = any(cell == "" for matrix in matrices.values() for cells in matrix for cell in cells)
    # 公式从未被 Excel 计算过时缓存值为空;回退成公式文本,避免这些单元格整块丢失。
    # 超过 10MB 的工作簿跳过二次解析,以免读两遍拖垮上传体验。
    if has_gap and len(raw) <= 10 * 1024 * 1024:
        _, _, formula_matrices = _xlsx_lines(raw, data_only=False)
        merged = 0
        for title, matrix in matrices.items():
            source = formula_matrices.get(title) or []
            for row_index, cells in enumerate(matrix):
                if row_index >= len(source):
                    continue
                for col_index, cell in enumerate(cells):
                    if cell == "" and col_index < len(source[row_index]):
                        replacement = source[row_index][col_index].strip()
                        if replacement:
                            cells[col_index] = replacement
                            merged += 1
        if merged:
            parts = []
            for title, matrix in matrices.items():
                parts.append(f"## Sheet: {title}")
                for cells in matrix:
                    if any(cell.strip() for cell in cells):
                        parts.append(" | ".join(cells).rstrip(" |"))
                if len(matrix) >= EXCEL_MAX_ROWS_PER_SHEET:
                    parts.append(f"…(该 sheet 超过 {EXCEL_MAX_ROWS_PER_SHEET} 行,已略去剩余)")
            notes.append("部分单元格只有公式、无计算缓存,已按公式文本导出")
            stats["rows"] = sum(
                1 for matrix in matrices.values() for cells in matrix
                if any(cell.strip() for cell in cells)
            )
    notes.insert(0, f"Excel: {stats['sheets']} 个 sheet / {stats['rows']} 行有效数据")
    return "\n".join(parts).strip(), {"notes": notes, "parser": "openpyxl"}


def _extract_csv(raw: bytes) -> str:
    text = _decode_text(raw)
    reader = csv.reader(io.StringIO(text))
    lines = [" | ".join(cell.strip() for cell in row) for row in reader]
    return "\n".join(line for line in lines if line.strip(" |")).strip()


async def _extract_image(raw: bytes, ext: str, filename: str) -> str:
    from langchain_core.messages import HumanMessage

    from deeptutor.testlab_backend.core.llms import get_document_image_model

    data_uri = f"data:{IMAGE_MIME[ext]};base64,{base64.b64encode(raw).decode()}"
    message = HumanMessage(
        content=[
            {"type": "text", "text": IMAGE_PROMPT},
            {"type": "image_url", "image_url": {"url": data_uri}},
        ]
    )
    try:
        response = await asyncio.wait_for(
            get_document_image_model().ainvoke(
                [message], timeout=PDF_VISION_PAGE_TIMEOUT,
            ),
            timeout=PDF_VISION_PAGE_TIMEOUT,
        )
    except Exception as exc:
        from deeptutor.testlab_backend.core.llms import is_model_timeout
        if is_model_timeout(exc):
            raise DocumentVisionTimeoutError() from exc
        raise
    return _content_to_text(response.content)


async def extract_text_from_upload(
    filename: str,
    raw: bytes,
    *,
    pdf_mode: str = "auto",
    max_text_chars: int = MAX_TEXT_CHARS,
) -> dict:
    """把上传文件抽取成纯文本,返回 {filename, file_type, text, chars, truncated, ...}

    pdf_mode:
      - "auto"(默认) 文本层优先,仅对扫描页做多模态视觉转写;
      - "text" 只做文本层抽取(最快,扫描件会得到空文本);
      - "vision" 整篇逐页视觉转写(确认是扫描件时使用,慢且依赖视觉模型)。
    max_text_chars: 抽取文本截断上限,默认 MAX_TEXT_CHARS;长文档链路可放大。

    除 base 字段外,还返回 pages/pages_read/total_chars/notes/parser,
    调用方可以据此如实告知"解析到了多少"。
    """
    if not filename:
        raise BadRequestException(message="缺少文件名")
    if pdf_mode not in ("auto", "text", "vision"):
        raise BadRequestException(message=f"非法 pdf_mode: {pdf_mode}")
    ext = "." + filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in DOC_EXTS | PDF_EXTS | EXCEL_EXTS | CSV_EXTS | TEXT_EXTS | IMAGE_EXTS:
        raise BadRequestException(
            message=f"不支持的文件类型 {ext or '(无扩展名)'},"
            "支持 docx/pdf/xlsx/csv/txt/md/json/yaml/xml 与 png/jpg/jpeg/webp/bmp/gif"
        )
    if not raw:
        raise BadRequestException(message="文件内容为空")
    if len(raw) > MAX_FILE_SIZE:
        raise BadRequestException(message="文件大小超过 20MB 限制")

    meta: dict = {"notes": [], "parser": ext.lstrip(".")}
    try:
        if ext in DOC_EXTS:
            text, meta = await asyncio.to_thread(_extract_docx, raw)
        elif ext in PDF_EXTS:
            if pdf_mode == "vision":
                text, meta = await _extract_pdf_vision(raw, filename)
            elif pdf_mode == "text":
                text, total_pages, pages_with_text = await asyncio.to_thread(_pdf_text_layer, raw)
                meta = {
                    "pages": total_pages,
                    "pages_read": total_pages,
                    "notes": [f"PDF 文本层: {pages_with_text}/{total_pages} 页"],
                    "parser": "pymupdf4llm",
                }
            else:
                text, meta = await _extract_pdf_auto(raw, filename)
        elif ext in EXCEL_EXTS:
            text, meta = await asyncio.to_thread(_extract_xlsx, raw)
        elif ext in CSV_EXTS:
            text = _extract_csv(raw)
        elif ext in TEXT_EXTS:
            text = _decode_text(raw).strip()
        else:
            text = await _extract_image(raw, ext, filename)
    except DocumentVisionTimeoutError:
        raise
    except BadRequestException:
        raise
    except Exception as e:
        logger.error("上传文件解析异常: error_type=%s", type(e).__name__)
        raise BadRequestException(message=f"文件解析失败: {type(e).__name__}") from e

    if not text:
        raise BadRequestException(message="未能从文件中提取到文本内容(可能是扫描件或空文件)")

    total_chars = len(text)
    text, truncated = _truncate(filename, text, max_text_chars)
    if truncated:
        meta["notes"] = [*(meta.get("notes") or []), f"原文 {total_chars} 字,仅保留前 {max_text_chars} 字"]
    notes = meta.pop("notes", []) or []
    return {
        "filename": filename,
        "file_type": ext.lstrip("."),
        "text": text,
        "chars": len(text),
        "truncated": truncated,
        "total_chars": total_chars,
        "pages": meta.get("pages"),
        "pages_read": meta.get("pages_read"),
        "parser": meta.get("parser"),
        "notes": notes,
    }

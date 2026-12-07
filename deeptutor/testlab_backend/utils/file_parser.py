"""
生成来源文件文本抽取。

支持:
- Word (.docx)        python-docx
- PDF (.pdf)          复用 agents 工具的 PyMuPDF4LLM/PyPDF2 管线
- Excel (.xlsx)       openpyxl
- CSV / 纯文本 / Markdown / JSON / YAML
- 图片 (png/jpg/jpeg/webp/bmp/gif)  多模态视觉模型提炼文字与结构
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
MAX_TEXT_CHARS = 30000
EXCEL_MAX_ROWS_PER_SHEET = 2000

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

PDF_VISION_MAX_PAGES = 30
PDF_VISION_DPI = 150
PDF_VISION_CONCURRENCY = 3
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


def _extract_docx(raw: bytes) -> str:
    """按文档顺序抽取段落与表格:标题转 Markdown 层级,表格转竖线行。"""
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(io.BytesIO(raw))
    parts: list[str] = []
    for child in document.element.body.iterchildren():
        if child.tag.endswith("}p"):
            para = Paragraph(child, document)
            text = para.text.rstrip()
            style = (para.style.name or "") if para.style else ""
            if style.startswith("Heading") and text:
                try:
                    level = int(style.split()[-1])
                except ValueError:
                    level = 2
                parts.append(f"{'#' * min(level, 6)} {text}")
            else:
                parts.append(text)
        elif child.tag.endswith("}tbl"):
            table = Table(child, document)
            for row in table.rows:
                parts.append(" | ".join(cell.text.strip() for cell in row.cells))
    return "\n".join(parts).strip()


def _extract_pdf(raw: bytes, filename: str) -> str:
    from deeptutor.testlab_backend.agents.tools.testcase.pdf_processor import extract_pdf_text

    return extract_pdf_text(raw, filename).strip()


def _extract_xlsx(raw: bytes) -> str:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    parts: list[str] = []
    for sheet in wb.worksheets:
        parts.append(f"## Sheet: {sheet.title}")
        for idx, row in enumerate(sheet.iter_rows(values_only=True)):
            if idx >= EXCEL_MAX_ROWS_PER_SHEET:
                parts.append(f"…(该 sheet 超过 {EXCEL_MAX_ROWS_PER_SHEET} 行,已略去剩余)")
                break
            cells = ["" if v is None else str(v) for v in row]
            if any(c.strip() for c in cells):
                parts.append(" | ".join(cells).rstrip(" |"))
    wb.close()
    return "\n".join(parts).strip()


def _extract_csv(raw: bytes) -> str:
    text = _decode_text(raw)
    reader = csv.reader(io.StringIO(text))
    lines = [" | ".join(cell.strip() for cell in row) for row in reader]
    return "\n".join(line for line in lines if line.strip(" |")).strip()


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


async def _extract_pdf_vision(raw: bytes, filename: str) -> str:
    """PDF 逐页渲染为图片后由多模态模型转写,保留表格与参数结构。"""
    import fitz
    from langchain_core.messages import HumanMessage

    from deeptutor.testlab_backend.core.llms import get_document_image_model, is_model_timeout

    def _render_pages() -> tuple[list[bytes], int]:
        with fitz.open(stream=raw, filetype="pdf") as doc:
            total = doc.page_count
            zoom = PDF_VISION_DPI / 72
            matrix = fitz.Matrix(zoom, zoom)
            pages = [
                doc.load_page(i).get_pixmap(matrix=matrix, alpha=False).tobytes("png")
                for i in range(min(total, PDF_VISION_MAX_PAGES))
            ]
        return pages, total

    pages, total_pages = await asyncio.to_thread(_render_pages)
    if not pages:
        raise BadRequestException(message="PDF 无页面内容")

    model = get_document_image_model()
    semaphore = asyncio.Semaphore(PDF_VISION_CONCURRENCY)

    async def _transcribe(idx: int, png: bytes) -> tuple[int, str]:
        async with semaphore:
            data_uri = f"data:image/png;base64,{base64.b64encode(png).decode()}"
            message = HumanMessage(
                content=[
                    {"type": "text", "text": PDF_VISION_PAGE_PROMPT.format(page_no=idx + 1)},
                    {"type": "image_url", "image_url": {"url": data_uri}},
                ]
            )
            try:
                response = await asyncio.wait_for(
                    model.ainvoke([message], timeout=PDF_VISION_PAGE_TIMEOUT),
                    timeout=PDF_VISION_PAGE_TIMEOUT
                )
            except Exception as exc:
                logger.error("PDF 视觉页识别失败: page=%d error_type=%s", idx + 1, type(exc).__name__)
                if is_model_timeout(exc):
                    raise DocumentVisionTimeoutError() from exc
                raise
            return idx, _content_to_text(response.content)

    logger.info("PDF 视觉识别开始: 总 %d 页,识别 %d 页", total_pages, len(pages))
    results = await asyncio.gather(*(_transcribe(i, p) for i, p in enumerate(pages)))
    ordered = [text for _, text in sorted(results)]
    logger.info("PDF 视觉识别完成: 页数=%d", len(ordered))

    parts = []
    if total_pages > len(pages):
        parts.append(f"(原文共 {total_pages} 页,视觉识别前 {len(pages)} 页)")
    parts.extend(f"### 第 {i + 1} 页\n\n{text}" for i, text in enumerate(ordered) if text)
    return "\n\n".join(parts).strip()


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
    pdf_mode: str = "text",
    max_text_chars: int = MAX_TEXT_CHARS,
) -> dict:
    """把上传文件抽取成纯文本,返回 {filename, file_type, text, chars, truncated}

    pdf_mode: "text" 走传统文本抽取(默认,快);"vision" 逐页渲染成图片交给
    多模态模型转写,表格/扫描件类接口文档准确度更高但更慢。
    max_text_chars: 抽取文本截断上限,默认 MAX_TEXT_CHARS;长文档链路可放大。
    """
    if not filename:
        raise BadRequestException(message="缺少文件名")
    if pdf_mode not in ("text", "vision"):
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

    try:
        if ext in DOC_EXTS:
            text = await asyncio.to_thread(_extract_docx, raw)
        elif ext in PDF_EXTS:
            if pdf_mode == "vision":
                text = await _extract_pdf_vision(raw, filename)
            else:
                text = await asyncio.to_thread(_extract_pdf, raw, filename)
        elif ext in EXCEL_EXTS:
            text = await asyncio.to_thread(_extract_xlsx, raw)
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

    text, truncated = _truncate(filename, text, max_text_chars)
    return {
        "filename": filename,
        "file_type": ext.lstrip("."),
        "text": text,
        "chars": len(text),
        "truncated": truncated,
    }

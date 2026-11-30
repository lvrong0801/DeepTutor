

import logging
from typing import Optional

import httpx
from langchain_core.tools import tool

from deeptutor.testlab_backend.agents.tools.testcase.pdf_processor import PDFProcessor

logger = logging.getLogger(__name__)
# type: ignore  MC80OmFIVnBZMlhsa0pYb2phTTZWRGN4T1E9PTo5ZTRhYWU5NA==

_pdf_processor = PDFProcessor(enable_cache=True)


@tool
async def parse_document_from_url(
    url: str,
    document_type: Optional[str] = None,
) -> dict[str, any]:
    """
    从 URL 下载并解析文档内容。

    支持的文档类型:
    - PDF: 使用 PyMuPDF4LLM (支持表格) 或 PyPDF2 (备用)
    - 图片: 返回图片信息，需要配合视觉模型使用
    - TXT: 纯文本解析

    Args:
        url: 文档的 URL (通常是 MinIO 预签名 URL)
        document_type: 文档 MIME 类型 (可选，用于优化解析策略)

    Returns:
        dict: 包含解析结果的字典
            - success: bool, 是否成功
            - content: str, 解析的文本内容
            - document_type: str, 文档类型
            - error: str, 错误信息 (如果失败)
    """
    try:
        logger.info(f"开始解析文档: {url} (类型: {document_type})")

        async with httpx.AsyncClient() as client:
            response = await client.get(url, timeout=60.0)
            response.raise_for_status()

        content_data = response.content
        detected_type = document_type or response.headers.get("content-type", "")
# pylint: disable  MS80OmFIVnBZMlhsa0pYb2phTTZWRGN4T1E9PTo5ZTRhYWU5NA==

        logger.info(f"文档下载完成，大小: {len(content_data)} 字节，类型: {detected_type}")

        if detected_type == "application/pdf" or url.lower().endswith(".pdf"):
            text_content = _pdf_processor.extract_text(content_data, filename="document.pdf")
            return {
                "success": True,
                "content": text_content,
                "document_type": "pdf",
                "size_bytes": len(content_data),
            }
# noqa  Mi80OmFIVnBZMlhsa0pYb2phTTZWRGN4T1E9PTo5ZTRhYWU5NA==

        elif detected_type.startswith("image/") or any(
            url.lower().endswith(ext) for ext in [".jpg", ".jpeg", ".png", ".gif", ".webp"]
        ):
            return {
                "success": True,
                "content": f"这是一张图片文件。\n\n图片URL: {url}\n\n请使用支持视觉的模型来分析这张图片的内容。",
                "document_type": "image",
                "image_url": url,
                "size_bytes": len(content_data),
            }

        elif detected_type == "text/plain" or url.lower().endswith(".txt"):
            try:
                text = content_data.decode('utf-8')
            except UnicodeDecodeError:
                text = content_data.decode('gbk', errors='ignore')

            return {
                "success": True,
                "content": text,
                "document_type": "text",
                "size_bytes": len(content_data),
            }

        else:
            return {
                "success": False,
                "error": f"不支持的文档类型: {detected_type}。建议将文档转换为 PDF 或 TXT 格式。",
                "document_type": detected_type,
            }

    except httpx.HTTPError as e:
        logger.error(f"下载文档失败: {e}")
        return {"success": False, "error": f"文档下载失败: {str(e)}"}
    except Exception as e:
        logger.error(f"文档解析失败: {e}", exc_info=True)
        return {"success": False, "error": f"文档解析失败: {str(e)}"}

# RAG 知识库工具不再走本模块代码直连:由 MCP 服务库(slug=rag)按 agent 绑定注入,
# 加载/探测/降级逻辑统一在 app/agents/tools/mcp_plugins.py。

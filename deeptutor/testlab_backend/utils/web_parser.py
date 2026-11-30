"""
前端网页抓取与结构化提取(用例设计来源)。

抓取公开可访问的 HTML 页面,提取:
- 页面标题 / 大纲(h1-h3)
- 正文文本
- 交互元素清单(表单字段、按钮、链接)——设计 UI/功能用例的关键证据

限定 http/https、2MB 内容上限、15s 超时;登录态页面暂不支持。
"""

import asyncio
import logging
from urllib.parse import urljoin, urlparse

import httpx

from deeptutor.testlab_backend.utils.exceptions import BadRequestException
from deeptutor.testlab_backend.utils.file_parser import MAX_TEXT_CHARS

logger = logging.getLogger(__name__)

MAX_HTML_BYTES = 2 * 1024 * 1024  # 2MB
FETCH_TIMEOUT = 15
MAX_FORMS = 10
MAX_FIELDS_PER_FORM = 20
MAX_BUTTONS = 30
MAX_LINKS = 40
MAX_OUTLINE = 20
MAX_TEXT_PART_CHARS = 10000

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36 ai-test-platform"
)

_NOISE_XPATH = "//script|//style|//noscript|//template|//svg|//iframe"
_FIELD_SKIP_TYPES = {"hidden", "submit", "button", "image", "reset", "file", "password-reset"}


def _validate_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise BadRequestException(message="请填写网页地址")
    if "://" not in url:
        url = f"https://{url}"
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise BadRequestException(message=f"不支持的网页地址: {url}")
    return url


async def _fetch_html(url: str) -> str:
    try:
        async with httpx.AsyncClient(
            timeout=FETCH_TIMEOUT,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
        ) as client:
            response = await client.get(url)
    except httpx.TimeoutException as e:
        raise BadRequestException(message=f"网页抓取超时({FETCH_TIMEOUT}s): {url}") from e
    except httpx.HTTPError as e:
        raise BadRequestException(message=f"网页抓取失败: {e}") from e

    if response.status_code >= 400:
        raise BadRequestException(message=f"网页返回状态码 {response.status_code}: {url}")
    content_type = response.headers.get("content-type", "")
    if content_type and "html" not in content_type.lower():
        raise BadRequestException(message=f"目标不是 HTML 页面(content-type: {content_type})")
    raw = response.content[:MAX_HTML_BYTES]
    try:
        return raw.decode(response.encoding or "utf-8", errors="replace")
    except (LookupError, TypeError):
        return raw.decode("utf-8", errors="replace")


def _norm(text: str, limit: int = 80) -> str:
    return " ".join((text or "").split())[:limit]


def _label_map(tree) -> dict[str, str]:
    return {
        el.get("for"): _norm(el.text_content())
        for el in tree.xpath("//label[@for]")
        if el.get("for")
    }


def _field_desc(el, labels: dict[str, str]) -> str:
    tag = el.tag.lower()
    ftype = (el.get("type") or "text").lower() if tag == "input" else tag
    name = el.get("name") or el.get("id") or ""
    label = (
        el.get("aria-label")
        or el.get("placeholder")
        or labels.get(el.get("id") or "", "")
        or name
    )
    parts = [p for p in (ftype, name and f"name={name}", label and f"「{_norm(label, 40)}」") if p]
    if el.get("required") is not None or el.get("aria-required") == "true":
        parts.append("必填")
    return " ".join(parts)


def _element_inventory(tree, base_url: str) -> list[str]:
    labels = _label_map(tree)
    lines: list[str] = []

    forms = tree.xpath("//form")[:MAX_FORMS]
    for i, form in enumerate(forms, 1):
        action = form.get("action") or ""
        method = (form.get("method") or "get").upper()
        head = f"表单 {i}"
        if action:
            head += f" ({method} {urljoin(base_url, action)})"
        lines.append(head)
        fields = []
        for el in form.xpath(".//input|.//select|.//textarea"):
            tag = el.tag.lower()
            ftype = (el.get("type") or "text").lower()
            if tag == "input" and ftype in _FIELD_SKIP_TYPES:
                continue
            desc = _field_desc(el, labels)
            if tag == "select":
                opts = [_norm(o.text_content(), 20) for o in el.xpath(".//option")][:10]
                if opts:
                    desc += f" 选项:{'/'.join(opts)}"
            fields.append(f"  - {desc}")
            if len(fields) >= MAX_FIELDS_PER_FORM:
                break
        lines.extend(fields)

    buttons: list[str] = []
    for el in tree.xpath("//button|//input[@type='submit' or @type='button']"):
        text = _norm(el.text_content() if el.tag == "button" else el.get("value") or "", 40)
        if text and text not in buttons:
            buttons.append(text)
        if len(buttons) >= MAX_BUTTONS:
            break
    if buttons:
        lines.append("按钮: " + "; ".join(f"「{b}」" for b in buttons))

    links: list[str] = []
    for el in tree.xpath("//a[@href]"):
        href = (el.get("href") or "").strip()
        text = _norm(el.text_content(), 40)
        if not text or href.startswith(("#", "javascript:")):
            continue
        entry = f"「{text}」-> {urljoin(base_url, href)}"
        if entry not in links:
            links.append(entry)
        if len(links) >= MAX_LINKS:
            break
    if links:
        lines.append("链接:")
        lines.extend(f"  - {l}" for l in links)
    return lines


def _build_text(url: str, html: str) -> str:
    from lxml import html as lxml_html

    tree = lxml_html.fromstring(html)
    for noisy in tree.xpath(_NOISE_XPATH):
        parent = noisy.getparent()
        if parent is not None:
            parent.remove(noisy)

    title = _norm(" ".join(tree.xpath("//title/text()")), 120) or _norm(
        " ".join(tree.xpath("//h1//text()")), 120
    )
    outline = [_norm(h.text_content(), 60) for h in tree.xpath("//h1|//h2|//h3")]
    outline = [o for o in outline if o][:MAX_OUTLINE]

    body = tree.find(".//body")
    if body is None:
        body = tree
    text_lines = [ln.strip() for ln in body.text_content().splitlines()]
    text = "\n".join(ln for ln in text_lines if ln)
    if len(text) > MAX_TEXT_PART_CHARS:
        text = text[:MAX_TEXT_PART_CHARS] + "\n…(正文过长已截断)"

    inventory = _element_inventory(tree, url)

    parts = [f"【页面标题】{title or '(无标题)'}", f"【页面地址】{url}"]
    if outline:
        parts.append("【页面大纲】\n" + " / ".join(outline))
    parts.append("【正文内容】\n" + text)
    if inventory:
        parts.append("【交互元素清单】(设计 UI/功能用例时以以下元素为准)\n" + "\n".join(inventory))
    return "\n\n".join(parts), title


async def extract_text_from_url(url: str) -> dict:
    """抓取网页并结构化提取,返回 {url, title, text, chars, truncated}"""
    url = _validate_url(url)
    html = await _fetch_html(url)
    try:
        text, title = await asyncio.to_thread(_build_text, url, html)
    except Exception as e:
        logger.exception("网页解析失败: %s", url)
        raise BadRequestException(message=f"网页内容解析失败: {e}") from e
    if not text.strip():
        raise BadRequestException(message="未能从网页中提取到有效内容(可能是纯 JS 渲染页面)")

    truncated = len(text) > MAX_TEXT_CHARS
    if truncated:
        text = text[:MAX_TEXT_CHARS] + f"\n\n…(页面内容过长已截断,原文共 {len(text)} 字符)"
    return {
        "url": url,
        "title": title or url,
        "text": text,
        "chars": len(text),
        "truncated": truncated,
    }

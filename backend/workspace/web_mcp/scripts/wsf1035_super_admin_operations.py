"""WSF-1035 超管运营仪表盘非破坏自动化测试。

来源: 子功能 4e78bbca-099f-49c8-9f14-268146b6017e (WSF-1035)
前置: test_data.precondition=超级管理员登录; custom_config.precondition 为空。
凭证: PR-1 Web 数据集「50020-超级管理员」, runtime_get 优先, 本地文件仓回退。
登录态: session 级 cached_login_state, probe_url=/workspace; 每用例新 context。
收尾: 仅关闭各用例 context, 不登出, 不修改任何业务数据。
"""

import json
import os
import re

import allure
import pytest
from playwright.sync_api import expect

from utils.auth_state import TOKEN_FACTORY_LOGIN, cached_login_state
from utils.runtime_store import runtime_get

DEFAULT_BASE_URL = "http://10.99.135.249:50020"
OPERATIONS_PATH = "/platform/operations"
OPERATIONS_URL = re.compile(r"/platform/operations(?:[?#].*)?$")
DATASET_NAME = "50020-超级管理员"
EMPTY_STATE_TEXT = re.compile(
    r"暂无|没有|无数据|未.*(?:数据|用量|部署)|no\s+data|empty|nothing",
    re.IGNORECASE,
)
ZERO_VALUE_TEXT = re.compile(r"(?:^|\s)0(?:\.0+)?(?:\s|$)")
PERCENT_TEXT = re.compile(r"\d+(?:\.\d+)?\s*%")

_WEBTEST_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
_LOCAL_STORE_DIR = os.path.join(_WEBTEST_ROOT, ".runtime_store_fallback")


def _as_account(value):
    """把 runtime/local JSON 值归一为账号 dict; 不记录或输出凭证。"""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, json.JSONDecodeError):
            return None
    if isinstance(value, dict) and value.get("username") and value.get("password"):
        return value
    return None


def _local_store_path(name):
    safe_name = name.replace("/", "_").replace("\\", "_")
    return os.path.join(_LOCAL_STORE_DIR, safe_name + ".json")


def _load_super_admin_account():
    """runtime_get 优先; 平台不可达/无有效值时回退本地文件仓。"""
    try:
        account = _as_account(runtime_get(DATASET_NAME))
    except Exception:
        account = None
    if account:
        return account

    try:
        with open(_local_store_path(DATASET_NAME), encoding="utf-8-sig") as file:
            account = _as_account(json.load(file))
    except (OSError, TypeError, json.JSONDecodeError):
        account = None
    if account:
        return account

    with allure.step("断言：超级管理员凭证可从运行时仓或本地文件仓读取"):
        pytest.fail("未找到有效凭证，请维护 Web 数据集「50020-超级管理员」或其本地回退文件")


@pytest.fixture(scope="session")
def super_admin_state(browser, base_url):
    """全 suite 只解析/建立一次登录态，缓存失效才由公共实现重新登录。"""
    account = _load_super_admin_account()
    return cached_login_state(
        browser,
        base_url or DEFAULT_BASE_URL,
        username=account["username"],
        password=account["password"],
        login=TOKEN_FACTORY_LOGIN,
        probe_url="/workspace",
    )


@pytest.fixture()
def super_admin_page(browser, base_url, super_admin_state):
    """每条用例独立 context/page; teardown 不调用任何登出接口或 UI。"""
    context = browser.new_context(
        base_url=base_url or DEFAULT_BASE_URL,
        ignore_https_errors=True,
        storage_state=super_admin_state,
    )
    page = context.new_page()
    try:
        yield page
    finally:
        context.close()


def _open_operations(page, base_url):
    with allure.step("步骤：以超级管理员登录态打开运营仪表盘"):
        page.goto(
            (base_url or DEFAULT_BASE_URL).rstrip("/") + OPERATIONS_PATH,
            wait_until="commit",
            timeout=30000,
        )


def _assert_operations_ready(page):
    with allure.step("断言：运营仪表盘路由正确且页面标题可见"):
        expect(
            page.get_by_role("heading", name="全平台运营仪表盘", exact=True)
        ).to_be_visible(timeout=30000)
        expect(page).to_have_url(OPERATIONS_URL, timeout=10000)


def _section_by_text(page, heading_name, marker):
    """定位包含指定 heading 与稳定文本/ARIA 标签的最近语义区块。"""
    heading = page.get_by_role("heading", name=heading_name, exact=True)
    return heading.locator(
        "xpath=ancestor::*[self::section or self::div]"
        f"[.//*[contains(normalize-space(.), '{marker}') or contains(@aria-label, '{marker}')]][1]"
    )


def _model_usage_section(page):
    return _section_by_text(page, "按模型统计使用量", "总 Token 数")


def _system_load_section(page):
    return _section_by_text(page, "系统负载", "CPU 使用率")


def _active_deployments_section(page):
    heading = page.get_by_role("heading", name="活跃部署", exact=True)
    return heading.locator(
        "xpath=ancestor::*[self::section or self::div][.//table][1]"
    )


def _non_empty_table_rows(table):
    """动态过滤空态行，不预设表格行数、模型名或排行。"""
    rows = table.get_by_role("row").filter(has=table.get_by_role("cell"))
    result = []
    for index in range(rows.count()):
        row = rows.nth(index)
        if not EMPTY_STATE_TEXT.search(row.inner_text()):
            result.append(row)
    return result


def _assert_model_data_or_empty(section):
    with allure.step("断言：模型用量为有效动态数据或明确空态/零数据图"):
        table = section.get_by_role("table")
        data_rows = _non_empty_table_rows(table) if table.count() else []
        legend_items = section.get_by_role("listitem")

        if data_rows:
            expect(data_rows[0]).to_be_visible()
            first_cells = data_rows[0].get_by_role("cell")
            expect(first_cells.first).not_to_be_empty()
        elif legend_items.count():
            expect(legend_items.first).to_be_visible()
            expect(legend_items.first).not_to_be_empty()
        else:
            empty_message = section.get_by_text(EMPTY_STATE_TEXT)
            if empty_message.count():
                expect(empty_message.first).to_be_visible()
            else:
                token_chart = section.get_by_role("img", name="总 Token 数", exact=True)
                request_chart = section.get_by_role("img", name="API 请求数", exact=True)
                expect(token_chart).to_be_visible()
                expect(request_chart).to_be_visible()
                expect(token_chart.locator("xpath=..")).to_contain_text(ZERO_VALUE_TEXT)
                expect(request_chart.locator("xpath=..")).to_contain_text(ZERO_VALUE_TEXT)


def _assert_active_deployment_rows(table):
    with allure.step("断言：活跃部署动态数据行结构正确或空表体有效"):
        rows = table.get_by_role("row").filter(has=table.get_by_role("cell"))
        row_count = rows.count()
        if row_count == 0:
            expect(table.locator("tbody")).to_be_attached()
            return

        for index in range(row_count):
            row = rows.nth(index)
            cells = row.get_by_role("cell")
            if cells.count() == 1 and EMPTY_STATE_TEXT.search(row.inner_text()):
                expect(row).to_be_visible()
                expect(cells.first).to_contain_text(EMPTY_STATE_TEXT)
            else:
                expect(cells).to_have_count(4)
                expect(cells.first).not_to_be_empty()


@allure.epic("京算词元工厂")
@allure.feature("超管运营仪表盘")
@allure.story("页面与核心区块")
@allure.title("WSF-1035-TC-001 超管查看运营仪表盘页面与核心区块")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag("PR-1", "WSF-1035", "WSF-1035-TC-001", "web", "super-admin", "non-destructive")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + OPERATIONS_PATH, name="WSF-1035 运营仪表盘")
@allure.description_html("""
<p><b>测试目的</b>：验证超级管理员只读访问运营仪表盘，页面与核心区块完整展示。</p>
<p><b>前置条件</b>：超级管理员登录；凭证来自「50020-超级管理员」，session 缓存登录态。</p>
<p><b>测试步骤</b>：新 context 打开 /platform/operations，检查 URL、标题、辅助信息和核心区块。</p>
<p><b>断言点</b>：目标 URL、全平台运营仪表盘、按模型统计使用量、系统负载、活跃部署。</p>
""")
def test_operations_page_and_core_sections(super_admin_page, base_url):
    page = super_admin_page
    _open_operations(page, base_url)
    _assert_operations_ready(page)

    with allure.step("断言：页面副标题与数据更新时间可见"):
        expect(page.get_by_text("统一查看全平台模型词元用量", exact=False)).to_be_visible()
        expect(page.get_by_text("数据更新于", exact=False)).to_be_visible()

    with allure.step("断言：三个核心区块标题均可见"):
        for name in ("按模型统计使用量", "系统负载", "活跃部署"):
            expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()


@allure.epic("京算词元工厂")
@allure.feature("超管运营仪表盘")
@allure.story("模型用量表或有效空态")
@allure.title("WSF-1035-TC-002 超管查看模型用量表或有效空态")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag("PR-1", "WSF-1035", "WSF-1035-TC-002", "web", "super-admin", "dynamic-data")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + OPERATIONS_PATH, name="WSF-1035 运营仪表盘")
@allure.description_html("""
<p><b>测试目的</b>：验证模型用量区块展示动态表格/图例，或展示有效空态/零数据图。</p>
<p><b>前置条件</b>：超级管理员登录；允许环境有数据或无数据，不预置业务数据。</p>
<p><b>测试步骤</b>：进入模型用量区块，检查统计标签并动态识别数据或空态。</p>
<p><b>断言点</b>：稳定标签和结构有效；不固定模型名、数量、统计值或排行。</p>
""")
def test_model_usage_data_or_valid_empty_state(super_admin_page, base_url):
    page = super_admin_page
    _open_operations(page, base_url)
    _assert_operations_ready(page)

    with allure.step("断言：模型用量区块与动态周期说明可见"):
        expect(
            page.get_by_role("heading", name="按模型统计使用量", exact=True)
        ).to_be_visible(timeout=30000)
        section = _model_usage_section(page)
        expect(section).to_be_visible()
        expect(section.get_by_text(re.compile(r"最近\s*\d+\s*天.*前\s*\d+"))).to_be_visible()

    with allure.step("断言：Token 与 API 统计标签及动态数值存在"):
        token_label = section.get_by_text("总 Token 数", exact=True).first
        request_label = section.get_by_text("API 请求数", exact=True).first
        expect(token_label).to_be_visible()
        expect(request_label).to_be_visible()
        expect(token_label.locator("xpath=..")).to_contain_text(re.compile(r"\d"))
        expect(request_label.locator("xpath=..")).to_contain_text(re.compile(r"\d"))

    _assert_model_data_or_empty(section)


@allure.epic("京算词元工厂")
@allure.feature("超管运营仪表盘")
@allure.story("系统负载与活跃部署表结构")
@allure.title("WSF-1035-TC-003 超管查看系统负载与活跃部署表结构")
@allure.severity(allure.severity_level.NORMAL)
@allure.tag("PR-1", "WSF-1035", "WSF-1035-TC-003", "web", "super-admin", "read-only")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + OPERATIONS_PATH, name="WSF-1035 运营仪表盘")
@allure.description_html("""
<p><b>测试目的</b>：验证系统负载四指标和活跃部署表格的稳定结构及动态有效性。</p>
<p><b>前置条件</b>：超级管理员登录；允许活跃部署为空，不创建或启停部署。</p>
<p><b>测试步骤</b>：检查负载标签和百分比格式，再检查活跃部署表头及动态行/空态。</p>
<p><b>断言点</b>：四指标、四列表头；不固定负载、部署名、行数或 Token 数值。</p>
""")
def test_system_load_and_active_deployment_structure(super_admin_page, base_url):
    page = super_admin_page
    _open_operations(page, base_url)
    _assert_operations_ready(page)

    with allure.step("断言：系统负载四指标可见且百分比格式有效"):
        expect(page.get_by_role("heading", name="系统负载", exact=True)).to_be_visible(
            timeout=30000
        )
        load_section = _system_load_section(page)
        expect(load_section).to_be_visible()
        for label_text in ("CPU 使用率", "内存使用率", "GPU 使用率", "显存使用率"):
            label = load_section.get_by_text(label_text, exact=True)
            expect(label).to_be_visible()
            expect(label.locator("xpath=..")).to_contain_text(PERCENT_TEXT)

    with allure.step("断言：活跃部署表头文案与顺序准确"):
        expect(page.get_by_role("heading", name="活跃部署", exact=True)).to_be_visible()
        deployment_section = _active_deployments_section(page)
        expect(deployment_section).to_be_visible()
        table = deployment_section.get_by_role("table")
        expect(table).to_be_visible()
        headers = table.get_by_role("columnheader")
        expect(headers).to_have_count(4)
        for index, header_text in enumerate(
            ("名称", "已分配显存 / 内存", "副本数", "Token 使用量")
        ):
            expect(headers.nth(index)).to_have_text(header_text, exact=True)

    _assert_active_deployment_rows(table)

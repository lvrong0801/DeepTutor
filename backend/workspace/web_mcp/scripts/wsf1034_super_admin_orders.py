"""WSF-1034 超管订单管理非破坏自动化测试。

来源: 子功能 9321eadf-ced3-4427-b6d8-f641328338ea (WSF-1034)
前置: 超级管理员登录；不提交新订单。
凭证: PR-1 Web 数据集「50020-超级管理员」，runtime_get 优先，本地文件仓回退。
登录态: session 级 cached_login_state + TOKEN_FACTORY_LOGIN，probe_url=/workspace。
隔离: 每用例独立 browser context/page，teardown 仅关闭 context，不登出。
安全边界: 不点击 + 录入订单或查看，不打开/臆造录入与详情弹窗，不写业务数据。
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
ORDERS_PATH = "/orders"
ORDERS_URL = re.compile(r"/orders(?:[?#].*)?$")
DATASET_NAME = "50020-超级管理员"
EMPTY_STATE_TEXT = re.compile(
    r"暂无|没有|无数据|未.*(?:数据|订单)|no\s+data|empty|nothing",
    re.IGNORECASE,
)
HEADER_PATTERNS = (
    re.compile(r"^\s*订单编号\s*$"),
    re.compile(r"^\s*类型\s*$"),
    re.compile(r"^\s*所属企业\s*$"),
    re.compile(r"^\s*创建时间\s*$"),
    re.compile(r"^\s*订单金额\s*$"),
    re.compile(r"^\s*支付状态\s*/\s*时间\s*$"),
    re.compile(r"^\s*录入人员\s*/\s*操作\s*$"),
)
TOTAL_TEXT = re.compile(r"共\s*([\d,]+)\s*条")
PAGE_SIZE_TEXT = (
    re.compile(r"(\d+)\s*条\s*/\s*页"),
    re.compile(r"每页\s*(\d+)\s*条"),
)

_WEBTEST_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
_LOCAL_STORE_DIR = os.path.join(_WEBTEST_ROOT, ".runtime_store_fallback")


def _as_account(value):
    """把 runtime/local JSON 值归一为账号 dict；不记录或输出凭证。"""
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
    """runtime_get 优先；平台不可达/无有效值时回退本地文件仓。"""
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
        (base_url or DEFAULT_BASE_URL).rstrip("/"),
        username=account["username"],
        password=account["password"],
        login=TOKEN_FACTORY_LOGIN,
        probe_url="/workspace",
    )


@pytest.fixture()
def super_admin_page(browser, base_url, super_admin_state):
    """每条用例独立 context/page；teardown 不调用任何登出接口或 UI。"""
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


def _open_orders(page, base_url):
    with allure.step("步骤：以超级管理员登录态打开订单管理"):
        page.goto(
            (base_url or DEFAULT_BASE_URL).rstrip("/") + ORDERS_PATH,
            wait_until="commit",
            timeout=30000,
        )


def _orders_table(page):
    return page.get_by_role("table").first


def _enterprise_combobox(page):
    """优先使用已实测的 role/name；兼容 placeholder 作为可访问名的实现。"""
    by_role = page.get_by_role("combobox", name="搜索并选择企业", exact=True)
    if by_role.count():
        return by_role.first
    return page.get_by_placeholder("搜索并选择企业", exact=True)


def _assert_orders_ready(page):
    with allure.step("断言：订单管理路由、标题和订单表格可见"):
        expect(page).to_have_url(ORDERS_URL, timeout=10000)
        expect(
            page.get_by_role("heading", name="订单管理", exact=True)
        ).to_be_visible(timeout=30000)
        expect(_orders_table(page)).to_be_visible(timeout=15000)


def _data_rows(table):
    """动态过滤空态行，不预设订单行数、订单号、金额或企业。"""
    rows = table.get_by_role("row").filter(has=table.get_by_role("cell"))
    result = []
    for index in range(rows.count()):
        row = rows.nth(index)
        text = " ".join(row.inner_text().split())
        if text and not EMPTY_STATE_TEXT.search(text):
            result.append(row)
    return result


def _exact_cell_text(value):
    return re.compile(r"^\s*" + re.escape(value) + r"\s*$")


def _assert_table_structure(table):
    with allure.step("断言：订单表格为 7 列且表头文案与顺序正确"):
        headers = table.get_by_role("columnheader")
        expect(headers).to_have_count(7)
        for index, pattern in enumerate(HEADER_PATTERNS):
            expect(headers.nth(index)).to_have_text(pattern)


def _assert_dynamic_rows_or_empty(table):
    rows = _data_rows(table)
    with allure.step("断言：动态订单行结构正确或表格为有效空态"):
        if rows:
            first_cells = rows[0].get_by_role("cell")
            expect(first_cells).to_have_count(7)
            expect(first_cells.first).not_to_be_empty()
            expect(
                rows[0].get_by_role("button", name="查看", exact=True)
            ).to_be_visible()
        else:
            expect(table.locator("tbody")).to_be_attached()
            empty_message = table.get_by_text(EMPTY_STATE_TEXT)
            if empty_message.count():
                expect(empty_message.first).to_be_visible()


def _pagination_root(page):
    """优先定位含总数的通用分页容器，不绑定具体 UI 框架。"""
    pagination = page.locator("[class*='pagination']").filter(has_text=TOTAL_TEXT)
    if pagination.count():
        return pagination.last
    total = page.get_by_text(TOTAL_TEXT, exact=False)
    if total.count():
        return total.last.locator(
            "xpath=ancestor::*[self::div or self::nav or self::ul][1]"
        )
    return page.locator("[class*='pagination']").last


def _pagination_control(page, root, direction):
    """兼容 button/link 的可访问名及通用分页 li 的 title。"""
    pattern = (
        re.compile(r"上一页|上页|previous|prev", re.IGNORECASE)
        if direction == "prev"
        else re.compile(r"下一页|下页|next", re.IGNORECASE)
    )
    for scope in (root, page):
        for role in ("button", "link"):
            controls = scope.get_by_role(role, name=pattern)
            if controls.count():
                return controls.first
        titled = scope.get_by_title(pattern)
        if titled.count():
            return titled.first
    return root.get_by_role("button", name=pattern).first


def _parse_total(text):
    match = TOTAL_TEXT.search(text)
    return int(match.group(1).replace(",", "")) if match else None


def _parse_page_size(text):
    for pattern in PAGE_SIZE_TEXT:
        match = pattern.search(text)
        if match:
            return int(match.group(1))
    return None


def _control_state_target(control):
    """li[title] 翻页控件的 disabled 状态可能记录在父级 li。"""
    return control.evaluate(
        """(element) => {
            const stateElement = element.closest('li') || element;
            return {
                tagName: element.tagName,
                disabled: element.disabled === true
                    || element.getAttribute('aria-disabled') === 'true'
                    || stateElement.getAttribute('aria-disabled') === 'true'
                    || /(?:^|\\s)disabled(?:\\s|$)/.test(stateElement.className || ''),
            };
        }"""
    )


def _assert_control_enabled(control, label):
    with allure.step(f"断言：{label}可用"):
        expect(control).to_be_visible()
        state = _control_state_target(control)
        if state["tagName"] == "BUTTON":
            expect(control).to_be_enabled()
        if state["disabled"]:
            pytest.fail(f"{label}处于禁用状态")


def _assert_control_disabled(control, label):
    with allure.step(f"断言：{label}不可用"):
        expect(control).to_be_visible()
        state = _control_state_target(control)
        if state["tagName"] == "BUTTON":
            expect(control).to_be_disabled()
        if not state["disabled"]:
            pytest.fail(f"{label}未处于禁用状态")


@allure.epic("京算词元工厂")
@allure.feature("超管订单管理")
@allure.story("页面与表结构")
@allure.title("WSF-1034-TC-001 超管查看订单管理页面与表结构")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag("PR-1", "WSF-1034", "WSF-1034-TC-001", "web", "super-admin", "non-destructive")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + ORDERS_PATH, name="WSF-1034 订单管理")
@allure.description_html("""
<p><b>测试目的</b>：验证超级管理员只读访问订单管理页面，页面入口和 7 列表格结构完整。</p>
<p><b>前置条件</b>：超级管理员登录；凭证来自「50020-超级管理员」，session 缓存登录态。</p>
<p><b>测试步骤</b>：新 context 打开 /orders，检查 URL、标题、录入入口、筛选控件、表头及动态行/空态。</p>
<p><b>断言点</b>：已实测控件和 7 列顺序正确；有数据时首行有查看入口；不点击录入或查看。</p>
""")
def test_orders_page_and_table_structure(super_admin_page, base_url):
    page = super_admin_page
    _open_orders(page, base_url)
    _assert_orders_ready(page)

    with allure.step("断言：订单管理入口和筛选控件完整可见"):
        expect(
            page.get_by_role("button", name="+ 录入订单", exact=True)
        ).to_be_visible()
        expect(page.get_by_placeholder("搜索订单号", exact=True)).to_be_visible()
        expect(_enterprise_combobox(page)).to_be_visible()
        expect(
            page.get_by_role("button", name="时间范围", exact=True)
        ).to_be_visible()

    table = _orders_table(page)
    _assert_table_structure(table)
    _assert_dynamic_rows_or_empty(table)


@allure.epic("京算词元工厂")
@allure.feature("超管订单管理")
@allure.story("动态首行订单号搜索")
@allure.title("WSF-1034-TC-002 使用动态首行订单号搜索并清空")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag("PR-1", "WSF-1034", "WSF-1034-TC-002", "web", "super-admin", "dynamic-data", "non-destructive")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + ORDERS_PATH, name="WSF-1034 订单管理")
@allure.description_html("""
<p><b>测试目的</b>：从当前首行读取订单编号，验证精确搜索和清空恢复，不固定任何订单数据。</p>
<p><b>前置条件</b>：超级管理员登录；当前环境有订单时执行搜索，无订单时明确跳过且不创建订单。</p>
<p><b>测试步骤</b>：读取首行第一列，填入搜索订单号并回车，核对结果后清空搜索并回车。</p>
<p><b>断言点</b>：结果行第一列均为动态订单号，结果数量不超过搜索前当前页；清空后原订单回到列表。</p>
""")
def test_dynamic_first_row_order_number_search(super_admin_page, base_url):
    page = super_admin_page
    _open_orders(page, base_url)
    _assert_orders_ready(page)
    table = _orders_table(page)
    initial_rows = _data_rows(table)

    if not initial_rows:
        with allure.step("断言：无订单数据时跳过动态搜索且不创建订单"):
            pytest.skip("当前环境无有效订单行，无法执行动态首行订单号搜索；未创建订单")

    first_cells = initial_rows[0].get_by_role("cell")
    with allure.step("步骤：读取当前首行第一列订单编号和搜索前动态表格内容"):
        order_number = " ".join(first_cells.first.inner_text().split())
        initial_row_count = len(initial_rows)
        initial_table_text = table.inner_text()

    with allure.step("断言：动态首行订单编号非空且首行有 7 个单元格"):
        expect(first_cells).to_have_count(7)
        expect(first_cells.first).not_to_be_empty()
        if not order_number:
            pytest.fail("当前首行订单编号为空，停止搜索以避免无效断言")

    search = page.get_by_placeholder("搜索订单号", exact=True)
    with allure.step("步骤：使用动态首行订单编号执行搜索"):
        search.fill(order_number)
        search.press("Enter")

    with allure.step("断言：搜索结果仅包含动态订单号且数量不超过搜索前当前页"):
        expect(search).to_have_value(order_number)
        matching_cells = table.get_by_role("cell", name=order_number, exact=True)
        expect(matching_cells.first).to_be_visible(timeout=15000)
        for row in initial_rows:
            initial_number = " ".join(
                row.get_by_role("cell").first.inner_text().split()
            )
            if initial_number != order_number:
                expect(
                    table.get_by_role("cell", name=initial_number, exact=True)
                ).to_have_count(0, timeout=15000)
        result_rows = _data_rows(table)
        if not result_rows:
            pytest.fail("搜索后没有有效订单行")
        if len(result_rows) > initial_row_count:
            pytest.fail("搜索后结果行数大于搜索前当前页行数")
        for row in result_rows:
            expect(row.get_by_role("cell").first).to_have_text(
                _exact_cell_text(order_number)
            )

    with allure.step("步骤：清空订单号搜索并恢复列表"):
        search.fill("")
        search.press("Enter")

    with allure.step("断言：搜索条件已清空且原动态订单回到有效列表"):
        expect(search).to_have_value("")
        expect(table).to_be_visible()
        expect(
            table.get_by_role("cell", name=order_number, exact=True).first
        ).to_be_visible(timeout=15000)
        expect(table).to_have_text(initial_table_text, timeout=15000)
        if not _data_rows(table):
            pytest.fail("清空搜索后没有有效订单行")


@allure.epic("京算词元工厂")
@allure.feature("超管订单管理")
@allure.story("企业筛选与时间范围入口")
@allure.title("WSF-1034-TC-003 企业筛选控件与时间范围入口")
@allure.severity(allure.severity_level.NORMAL)
@allure.tag("PR-1", "WSF-1034", "WSF-1034-TC-003", "web", "super-admin", "read-only", "non-destructive")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + ORDERS_PATH, name="WSF-1034 订单管理")
@allure.description_html("""
<p><b>测试目的</b>：验证企业筛选 combobox 和时间范围 button 的入口可见且可用。</p>
<p><b>前置条件</b>：超级管理员登录；不选择企业、不设置时间、不提交筛选。</p>
<p><b>测试步骤</b>：打开 /orders，仅检查两个入口及搜索条件、路由；不展开任何弹层。</p>
<p><b>断言点</b>：企业 combobox 和时间范围 button 可见可用；订单号搜索为空，URL 保持 /orders。</p>
""")
def test_enterprise_filter_and_time_range_entry(super_admin_page, base_url):
    page = super_admin_page
    _open_orders(page, base_url)
    _assert_orders_ready(page)

    with allure.step("断言：企业筛选 combobox 与时间范围 button 可见且可用"):
        enterprise = _enterprise_combobox(page)
        time_range = page.get_by_role("button", name="时间范围", exact=True)
        expect(enterprise).to_be_visible()
        expect(enterprise).to_be_enabled()
        expect(time_range).to_be_visible()
        expect(time_range).to_be_enabled()

    with allure.step("断言：仅验证入口，未改变订单号条件或订单管理路由"):
        expect(page.get_by_placeholder("搜索订单号", exact=True)).to_have_value("")
        expect(page).to_have_url(ORDERS_URL)


@allure.epic("京算词元工厂")
@allure.feature("超管订单管理")
@allure.story("按动态总数验证分页")
@allure.title("WSF-1034-TC-004 分页按总数条件验证")
@allure.severity(allure.severity_level.NORMAL)
@allure.tag("PR-1", "WSF-1034", "WSF-1034-TC-004", "web", "super-admin", "pagination", "dynamic-data", "non-destructive")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + ORDERS_PATH, name="WSF-1034 订单管理")
@allure.description_html("""
<p><b>测试目的</b>：按页面动态总数和每页条数验证空数据、单页、多页三种分页分支。</p>
<p><b>前置条件</b>：超级管理员登录；不预置订单，不固定总页数、页大小或订单数量。</p>
<p><b>测试步骤</b>：读取分页总数/页大小；仅当总数大于页大小时点击下一页，再点击上一页。</p>
<p><b>断言点</b>：总数和页大小有效；单页不翻页；多页表格内容变化且可返回首页；路由不变。</p>
""")
def test_pagination_conditionally_by_total(super_admin_page, base_url):
    page = super_admin_page
    _open_orders(page, base_url)
    _assert_orders_ready(page)
    table = _orders_table(page)
    pagination = _pagination_root(page)

    with allure.step("断言：通用分页区域可见且总数可解析"):
        expect(pagination).to_be_visible(timeout=15000)
        pagination_text = " ".join(pagination.inner_text().split())
        total = _parse_total(pagination_text)
        if total is None or total < 0:
            pytest.fail("通用分页区域未提供可解析的非负总条数")

    rows = _data_rows(table)
    with allure.step("步骤：读取动态每页条数并以当前行数作为无页大小文案时的回退"):
        page_size = _parse_page_size(pagination_text)
        if page_size is None and total > 0:
            page_size = len(rows)

    with allure.step("断言：空数据或有效页大小满足动态分页前置"):
        if total == 0:
            if rows:
                pytest.fail("分页总数为 0 但表格仍存在有效订单行")
            expect(table.locator("tbody")).to_be_attached()
            return
        if page_size is None or page_size <= 0:
            pytest.fail("有订单时无法从分页或当前行动态确定正的每页条数")

    next_control = _pagination_control(page, pagination, "next")
    if total <= page_size:
        with allure.step("断言：单页时当前有效行数等于总数"):
            if len(rows) != total:
                pytest.fail("单页当前有效行数与分页总数不一致")
        _assert_control_disabled(next_control, "单页下一页")
        return

    with allure.step("断言：多页时首页有有效数据且下一页入口存在"):
        if not rows:
            pytest.fail("分页总数大于每页条数但首页没有有效订单行")
        expect(next_control).to_be_visible()
    _assert_control_enabled(next_control, "多页下一页")

    with allure.step("步骤：记录首页表格内容并点击下一页"):
        first_page_text = table.inner_text()
        next_control.click()

    with allure.step("断言：下一页表格内容变化且存在有效订单行"):
        expect(table).not_to_have_text(first_page_text, timeout=15000)
        if not _data_rows(table):
            pytest.fail("下一页没有有效订单行")

    previous_control = _pagination_control(page, pagination, "prev")
    _assert_control_enabled(previous_control, "翻页后的上一页")

    with allure.step("步骤：点击上一页返回首页"):
        previous_control.click()

    with allure.step("断言：返回首页后表格内容恢复且路由保持订单管理"):
        expect(table).to_have_text(first_page_text, timeout=15000)
        expect(page).to_have_url(ORDERS_URL)

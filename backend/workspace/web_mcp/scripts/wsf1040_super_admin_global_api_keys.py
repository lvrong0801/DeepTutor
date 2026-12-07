"""WSF-1040 超管全局 API Key 非破坏自动化测试。

来源: 子功能 2ecac9d2-fd9d-4768-b116-402b6fd52a2d (WSF-1040)
站点: http://10.99.135.249:50020/api-keys
凭证: PR-1 Web 数据集「50020-超级管理员」, runtime_get 优先, 本地文件仓回退。
登录态: session 级 cached_login_state, TOKEN_FACTORY_LOGIN, probe_url=/workspace。
隔离: 每用例独立 context/page; teardown 仅关闭 context, 不登出。
安全: 不点击查看, 不创建/复制/修改密钥, 不写业务数据, 不臆造详情弹窗。
"""

import json
import os
import re
import uuid

import allure
import pytest
from playwright.sync_api import expect

from utils.auth_state import TOKEN_FACTORY_LOGIN, cached_login_state
from utils.runtime_store import runtime_get

DEFAULT_BASE_URL = "http://10.99.135.249:50020"
API_KEYS_PATH = "/api-keys"
API_KEYS_URL = re.compile(r"/api-keys(?:[?#].*)?$")
DATASET_NAME = "50020-超级管理员"
TABLE_HEADERS = (
    "Key 名称",
    "用户",
    "用户标签",
    "密钥（脱敏）",
    "创建时间",
    "状态",
    "最后使用时间",
    "操作",
)
METRIC_LABELS = ("有效密钥", "已停用", "限流规则")
LOADING_TEXT = re.compile(r"加载中|正在加载|loading", re.IGNORECASE)
EMPTY_STATE_TEXT = re.compile(
    r"暂无|没有|无数据|未找到|未.*(?:数据|密钥)|no\s+data|empty|nothing",
    re.IGNORECASE,
)
TOTAL_TEXT = re.compile(r"共\s*([\d,]+)\s*条")
PAGE_SIZE_PATTERNS = (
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
    """runtime_get 优先；平台不可达或无有效值时回退本地文件仓。"""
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


def _open_api_keys(page, base_url):
    with allure.step("步骤：以超级管理员登录态打开全局 API Key 页面"):
        page.goto(
            (base_url or DEFAULT_BASE_URL).rstrip("/") + API_KEYS_PATH,
            wait_until="commit",
            timeout=30000,
        )


def _api_keys_table(page):
    return page.get_by_role("table").first


def _search_box(page):
    return page.get_by_role("textbox", name="搜索 Key 名称", exact=True)


def _assert_api_keys_ready(page):
    with allure.step("断言：API Key 路由、标题、搜索框和密钥表格已加载"):
        expect(page).to_have_url(API_KEYS_URL, timeout=15000)
        expect(
            page.get_by_role("heading", name="API Key 管理", exact=True)
        ).to_be_visible(timeout=30000)
        expect(_search_box(page)).to_be_visible(timeout=15000)
        expect(_api_keys_table(page)).to_be_visible(timeout=15000)


def _wait_loading_finished(page):
    """等待实际加载提示消失；不把加载提示或固定等待当作结果断言。"""
    with allure.step("断言：密钥列表加载提示已消失"):
        table = _api_keys_table(page)
        scope = table if table.count() else page
        loading = scope.get_by_text(LOADING_TEXT)
        for index in range(loading.count()):
            item = loading.nth(index)
            if item.is_visible():
                expect(item).to_be_hidden(timeout=30000)


def _data_rows(page):
    """仅把恰好含 8 个真实 cell 的行视为数据行，排除合并单元格空态/加载行。"""
    table = _api_keys_table(page)
    candidates = table.locator("tr:has(td:nth-child(8))")
    rows = []
    for index in range(candidates.count()):
        row = candidates.nth(index)
        if row.get_by_role("cell").count() == 8:
            rows.append(row)
    return rows


def _normalized_text(locator):
    return " ".join(locator.inner_text().split())


def _submit_search(page, value):
    with allure.step("步骤：填写 Key 名称搜索条件并回车"):
        search = _search_box(page)
        search.fill(value)
        search.press("Enter")
        # 仅覆盖输入防抖窗口；后续仍须通过旧行消失、目标行和加载状态断言结果。
        page.wait_for_timeout(400)


def _assert_table_structure(page):
    with allure.step("断言：密钥表格为 8 列且列头文案与顺序准确"):
        headers = _api_keys_table(page).get_by_role("columnheader")
        expect(headers).to_have_count(len(TABLE_HEADERS))
        for index, header_text in enumerate(TABLE_HEADERS):
            expect(headers.nth(index)).to_have_text(
                re.compile(r"^\s*" + re.escape(header_text) + r"\s*$")
            )


def _assert_search_results(page, key_name, initial_row_count, other_initial_names):
    table = _api_keys_table(page)
    with allure.step("断言：动态名称搜索已应用且旧的不匹配结果已排除"):
        expect(_search_box(page)).to_have_value(key_name)
        expect(
            table.get_by_role("cell", name=key_name, exact=True).first
        ).to_be_visible(timeout=15000)
        for old_name in other_initial_names:
            expect(
                table.get_by_role("cell", name=old_name, exact=True)
            ).to_have_count(0, timeout=15000)

    _wait_loading_finished(page)
    with allure.step("断言：所有结果匹配动态名称且数量不超过搜索前当前页"):
        rows = _data_rows(page)
        if not rows:
            pytest.fail("动态 Key 名称搜索后没有有效数据行")
        if len(rows) > initial_row_count:
            pytest.fail("搜索后结果行数大于搜索前当前页有效行数")
        for row in rows:
            expect(row.get_by_role("cell")).to_have_count(8)
            expect(row.get_by_role("cell").first).to_contain_text(key_name)
        expect(page).to_have_url(API_KEYS_URL)


def _pagination_root(page):
    """优先 navigation「分页」，兼容含总数的通用分页容器。"""
    navigation = page.get_by_role("navigation", name="分页", exact=True)
    if navigation.count():
        return navigation.first
    pagination = page.locator("[class*='pagination']").filter(has_text=TOTAL_TEXT)
    if pagination.count():
        return pagination.last
    total = page.get_by_text(TOTAL_TEXT, exact=False)
    if total.count():
        return total.last.locator(
            "xpath=ancestor::*[self::nav or self::div or self::ul][1]"
        )
    return page.locator("[class*='pagination']").last


def _read_pagination(pagination):
    text = _normalized_text(pagination)
    total_match = TOTAL_TEXT.search(text)
    size_combo = pagination.get_by_role("combobox", name="每页条数", exact=True)
    size_text = text
    if size_combo.count():
        selected = size_combo.first.locator("option:checked")
        size_text = _normalized_text(selected.first) if selected.count() else _normalized_text(size_combo.first)

    size_match = None
    for pattern in PAGE_SIZE_PATTERNS:
        size_match = pattern.search(size_text) or pattern.search(text)
        if size_match:
            break

    with allure.step("断言：分页总数和每页条数可解析且数值合法"):
        if not total_match:
            pytest.fail("通用分页区域未提供可解析的总条数")
        if not size_match:
            pytest.fail("通用分页区域未提供可解析的每页条数")
        total = int(total_match.group(1).replace(",", ""))
        page_size = int(size_match.group(1))
        if total < 0:
            pytest.fail("分页总数不能为负数")
        if page_size <= 0:
            pytest.fail("每页条数必须为正数")
    return total, page_size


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


def _control_state(control):
    """读取控件自身及父级 li 的禁用状态，兼容不同通用分页实现。"""
    return control.evaluate(
        """(element) => {
            const stateElement = element.closest('li') || element;
            return {
                disabled: element.disabled === true
                    || element.getAttribute('aria-disabled') === 'true'
                    || stateElement.getAttribute('aria-disabled') === 'true'
                    || /(?:^|\\s)disabled(?:\\s|$)/.test(String(stateElement.className || '')),
            };
        }"""
    )


def _assert_control_enabled(control, label):
    with allure.step(f"断言：{label}可用"):
        expect(control).to_be_visible()
        if _control_state(control)["disabled"]:
            pytest.fail(f"{label}处于禁用状态")


def _assert_control_disabled(control, label):
    with allure.step(f"断言：{label}不可用"):
        expect(control).to_be_visible()
        if not _control_state(control)["disabled"]:
            pytest.fail(f"{label}未处于禁用状态")


@allure.epic("京算词元工厂")
@allure.feature("WSF-1040 超管全局 API Key")
@allure.story("页面、指标、表结构与只读权限")
@allure.title("WSF-1040-TC-001 页面、指标、表结构与只读权限")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag("PR-1", "WSF-1040", "WSF-1040-TC-001", "web", "super-admin", "api-keys", "non-destructive")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + API_KEYS_PATH, name="WSF-1040 超管全局 API Key")
@allure.description_html("""
<p><b>测试目的</b>：验证超管全局 API Key 页面、动态指标、固定 8 列和只读权限边界。</p>
<p><b>前置条件</b>：数据集「50020-超级管理员」登录；session 缓存登录态，每用例独立 context；允许有数据或无数据。</p>
<p><b>测试步骤</b>：打开 /api-keys，检查概要、指标、表头、动态首行操作列及创建入口。</p>
<p><b>断言点</b>：8 列顺序准确；有数据时首行 8 个 cell 且操作列只有查看；无创建按钮；绝不点击查看。</p>
""")
def test_api_keys_page_metrics_structure_and_read_only(super_admin_page, base_url):
    page = super_admin_page
    _open_api_keys(page, base_url)
    _assert_api_keys_ready(page)
    _wait_loading_finished(page)

    with allure.step("断言：页面说明、密钥列表和搜索入口完整可见"):
        for text in ("接口调用校验说明", "密钥列表"):
            expect(page.get_by_text(text, exact=True).first).to_be_visible()
        expect(_search_box(page)).to_be_visible()

    with allure.step("断言：三个动态指标标签及其非空动态内容区域可见"):
        for label in METRIC_LABELS:
            label_locator = page.get_by_text(label, exact=True).first
            expect(label_locator).to_be_visible()
            metric = label_locator.locator("xpath=..")
            expect(metric).to_be_visible()
            expect(metric).not_to_have_text(
                re.compile(r"^\s*" + re.escape(label) + r"\s*$")
            )

    _assert_table_structure(page)
    rows = _data_rows(page)
    with allure.step("断言：有数据时首行 8 个 cell 且操作列只有只读查看入口"):
        if rows:
            cells = rows[0].get_by_role("cell")
            expect(cells).to_have_count(8)
            operation = cells.nth(7)
            expect(operation.get_by_role("button")).to_have_count(1)
            expect(
                operation.get_by_role("button", name="查看", exact=True)
            ).to_be_visible()
            expect(operation.get_by_role("link")).to_have_count(0)
            expect(operation.get_by_role("textbox")).to_have_count(0)
            expect(operation).to_have_text(re.compile(r"^\s*查看\s*$"))
        else:
            allure.attach(
                "当前环境没有有效数据行；不固定空态文案，也不创建 Key。",
                name="动态数据状态",
                attachment_type=allure.attachment_type.TEXT,
            )

    with allure.step("断言：页面不存在创建 API Key 按钮"):
        expect(
            page.get_by_role("button", name=re.compile(r"创建\s*API\s*Key", re.IGNORECASE))
        ).to_have_count(0)


@allure.epic("京算词元工厂")
@allure.feature("WSF-1040 超管全局 API Key")
@allure.story("动态首行 Key 名称搜索")
@allure.title("WSF-1040-TC-002 动态首行 Key 名称搜索与清空恢复")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag("PR-1", "WSF-1040", "WSF-1040-TC-002", "web", "super-admin", "api-keys", "dynamic-data", "non-destructive")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + API_KEYS_PATH, name="WSF-1040 超管全局 API Key")
@allure.description_html("""
<p><b>测试目的</b>：使用当前首行 Key 名称验证搜索和清空恢复，不依赖固定测试数据。</p>
<p><b>前置条件</b>：超级管理员登录；有有效数据时执行，无数据时明确跳过且不创建 Key。</p>
<p><b>测试步骤</b>：读取首行第一列，搜索并核对动态结果，再清空搜索并验证原行恢复。</p>
<p><b>断言点</b>：结果名称匹配、目标行可见、数量不超过搜索前当前页；清空后原动态行恢复。</p>
""")
def test_dynamic_first_row_key_name_search(super_admin_page, base_url):
    page = super_admin_page
    _open_api_keys(page, base_url)
    _assert_api_keys_ready(page)
    _wait_loading_finished(page)
    initial_rows = _data_rows(page)

    if not initial_rows:
        with allure.step("断言：无有效数据行时跳过动态搜索且不创建 Key"):
            pytest.skip("当前环境无有效 API Key 数据行，无法执行动态首行搜索；未创建 Key")

    with allure.step("步骤：读取当前首行 Key 名称和搜索前动态行信息"):
        first_cells = initial_rows[0].get_by_role("cell")
        key_name = _normalized_text(first_cells.first)
        initial_row_count = len(initial_rows)
        initial_names = [
            _normalized_text(row.get_by_role("cell").first) for row in initial_rows
        ]
        other_initial_names = sorted({name for name in initial_names if name != key_name})

    with allure.step("断言：动态首行名称非空且首行结构为 8 个 cell"):
        expect(first_cells).to_have_count(8)
        if not key_name:
            pytest.fail("当前首行 Key 名称为空，停止搜索以避免无效断言")

    _submit_search(page, key_name)
    _assert_search_results(page, key_name, initial_row_count, other_initial_names)

    _submit_search(page, "")
    with allure.step("断言：清空后搜索值为空且搜索前其它动态行恢复"):
        expect(_search_box(page)).to_have_value("")
        for old_name in other_initial_names:
            expect(
                _api_keys_table(page).get_by_role("cell", name=old_name, exact=True).first
            ).to_be_visible(timeout=15000)

    _wait_loading_finished(page)
    with allure.step("断言：原动态 Key 行恢复且清空后的列表存在有效数据"):
        expect(
            _api_keys_table(page).get_by_role("cell", name=key_name, exact=True).first
        ).to_be_visible(timeout=15000)
        if not _data_rows(page):
            pytest.fail("清空搜索后没有有效 API Key 数据行")
        expect(page).to_have_url(API_KEYS_URL)


@allure.epic("京算词元工厂")
@allure.feature("WSF-1040 超管全局 API Key")
@allure.story("唯一不存在关键字搜索")
@allure.title("WSF-1040-TC-003 唯一不存在关键字搜索与真实空结果")
@allure.severity(allure.severity_level.NORMAL)
@allure.tag("PR-1", "WSF-1040", "WSF-1040-TC-003", "web", "super-admin", "api-keys", "empty-state", "non-destructive")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + API_KEYS_PATH, name="WSF-1040 超管全局 API Key")
@allure.description_html("""
<p><b>测试目的</b>：验证唯一不存在关键字返回真实空结果，而非旧列表或加载状态。</p>
<p><b>前置条件</b>：超级管理员登录；运行时 UUID 生成关键字，不创建任何搜索数据。</p>
<p><b>测试步骤</b>：记录当前名称，搜索唯一关键字，等待旧结果消失和加载结束。</p>
<p><b>断言点</b>：旧名称 cell 消失且有效行数为 0；空态仅按运行时实际文本记录，不固定文案。</p>
""")
def test_unique_nonexistent_key_search_empty_result(super_admin_page, base_url):
    page = super_admin_page
    _open_api_keys(page, base_url)
    _assert_api_keys_ready(page)
    _wait_loading_finished(page)

    with allure.step("步骤：记录当前真实 Key 名称并生成唯一不存在关键字"):
        initial_names = [
            _normalized_text(row.get_by_role("cell").first) for row in _data_rows(page)
        ]
        keyword = f"__WSF1040_NO_MATCH_{uuid.uuid4().hex}__"

    with allure.step("断言：运行时唯一关键字不等于任何当前真实 Key 名称"):
        if keyword in initial_names:
            pytest.fail("运行时唯一关键字与当前真实 Key 名称冲突")

    _submit_search(page, keyword)
    with allure.step("断言：无结果搜索值已应用且搜索前旧数据 cell 全部消失"):
        expect(_search_box(page)).to_have_value(keyword)
        table = _api_keys_table(page)
        for old_name in initial_names:
            expect(
                table.get_by_role("cell", name=old_name, exact=True)
            ).to_have_count(0, timeout=15000)

    _wait_loading_finished(page)
    with allure.step("断言：加载结束后为零有效数据行或可见的真实空态"):
        rows = _data_rows(page)
        if rows:
            pytest.fail("唯一不存在关键字搜索后仍存在有效 API Key 数据行")
        table = _api_keys_table(page)
        empty_candidates = table.get_by_text(EMPTY_STATE_TEXT)
        visible_empty_texts = []
        for index in range(empty_candidates.count()):
            candidate = empty_candidates.nth(index)
            if candidate.is_visible():
                text = _normalized_text(candidate)
                if text and text not in visible_empty_texts:
                    visible_empty_texts.append(text)
        if visible_empty_texts:
            allure.attach(
                "\n".join(visible_empty_texts),
                name="运行时实际空态文本",
                attachment_type=allure.attachment_type.TEXT,
            )
        expect(page).to_have_url(API_KEYS_URL)


@allure.epic("京算词元工厂")
@allure.feature("WSF-1040 超管全局 API Key")
@allure.story("按动态总数条件验证分页")
@allure.title("WSF-1040-TC-004 按动态总数条件验证分页")
@allure.severity(allure.severity_level.NORMAL)
@allure.tag("PR-1", "WSF-1040", "WSF-1040-TC-004", "web", "super-admin", "api-keys", "pagination", "dynamic-data", "non-destructive")
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + API_KEYS_PATH, name="WSF-1040 超管全局 API Key")
@allure.description_html("""
<p><b>测试目的</b>：按实时总数和每页条数验证空数据、单页和多页分页分支。</p>
<p><b>前置条件</b>：超级管理员登录；不固定总数、页大小或页数，不预置密钥。</p>
<p><b>测试步骤</b>：解析分页 N/page_size；单页和空数据不翻页，多页进入下一页后返回首页。</p>
<p><b>断言点</b>：行数与边界状态正确；多页内容变化且首页可恢复；URL 始终保持 /api-keys。</p>
""")
def test_pagination_conditionally_by_dynamic_total(super_admin_page, base_url):
    page = super_admin_page
    _open_api_keys(page, base_url)
    _assert_api_keys_ready(page)
    _wait_loading_finished(page)
    table = _api_keys_table(page)
    pagination = _pagination_root(page)

    with allure.step("断言：通用分页区域可见"):
        expect(pagination).to_be_visible(timeout=15000)

    total, page_size = _read_pagination(pagination)
    rows = _data_rows(page)
    previous_control = _pagination_control(page, pagination, "prev")
    next_control = _pagination_control(page, pagination, "next")

    with allure.step("断言：首页有效行数不超过动态页大小且路由正确"):
        if len(rows) > page_size:
            pytest.fail("首页有效数据行数超过动态每页条数")
        expect(page).to_have_url(API_KEYS_URL)
    _assert_control_disabled(previous_control, "首页上一页")

    if total == 0:
        with allure.step("断言：总数为 0 时表格没有有效数据行"):
            if rows:
                pytest.fail("分页总数为 0 但表格仍存在有效 API Key 数据行")
        _assert_control_disabled(next_control, "空数据下一页")
        return

    if total <= page_size:
        with allure.step("断言：单页时当前有效行数等于动态总数"):
            if len(rows) != total:
                pytest.fail("单页当前有效行数与分页总数不一致")
        _assert_control_disabled(next_control, "单页下一页")
        return

    with allure.step("断言：多页时首页存在有效数据行"):
        if not rows:
            pytest.fail("分页总数大于每页条数但首页没有有效 API Key 数据行")
    _assert_control_enabled(next_control, "多页下一页")

    with allure.step("步骤：记录首页表格内容并点击下一页"):
        first_page_text = table.inner_text()
        next_control.click()

    with allure.step("断言：下一页内容变化、行数合法且路由保持 API Key 页面"):
        expect(table).not_to_have_text(first_page_text, timeout=15000)
        _wait_loading_finished(page)
        next_rows = _data_rows(page)
        if not next_rows:
            pytest.fail("下一页没有有效 API Key 数据行")
        if len(next_rows) > page_size:
            pytest.fail("下一页有效数据行数超过动态每页条数")
        for row in next_rows:
            expect(row.get_by_role("cell")).to_have_count(8)
        expect(page).to_have_url(API_KEYS_URL)

    previous_control = _pagination_control(page, pagination, "prev")
    _assert_control_enabled(previous_control, "翻页后的上一页")

    with allure.step("步骤：点击上一页返回首页"):
        previous_control.click()

    with allure.step("断言：返回首页后表格内容恢复且路由不变"):
        expect(table).to_have_text(first_page_text, timeout=15000)
        _wait_loading_finished(page)
        expect(page).to_have_url(API_KEYS_URL)

    previous_control = _pagination_control(page, pagination, "prev")
    _assert_control_disabled(previous_control, "返回首页后的上一页")

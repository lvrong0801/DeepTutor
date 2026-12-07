"""WSF-1042 超管公告消息非破坏自动化测试。

来源: 子功能 87db3ce6-bd39-42af-b9a5-76de26f4ef0d (WSF-1042)
前置: 超级管理员登录；数据集「50020-超级管理员」runtime_get 优先、本地文件仓回退。
登录态: session 级 cached_login_state/TOKEN_FACTORY_LOGIN，probe_url=/workspace。
隔离: 每条用例独立 context/page，共享 storage_state，teardown 不登出。
安全: 只读页面与查询筛选；发布入口仅断言可见，不点击、不打开弹窗、不发布公告。
数据: 接受实际公告内容或「暂时还没有公告消息」，不固定公告数量或内容。
"""

import json
import os
import re
import time

import allure
import pytest
from playwright.sync_api import expect

from utils.auth_state import TOKEN_FACTORY_LOGIN, cached_login_state
from utils.runtime_store import runtime_get

DEFAULT_BASE_URL = "http://10.99.135.249:50020"
ANNOUNCEMENTS_PATH = "/platform/announcements"
ANNOUNCEMENTS_URL = re.compile(r"/platform/announcements(?:[?#].*)?$")
DATASET_NAME = "50020-超级管理员"
CATEGORIES = ("全部", "系统通知", "系统告警", "活动消息", "用户消息")
EMPTY_STATE_TEXT = "暂时还没有公告消息"
DEFAULT_STATUS_LABELS = {"全部发布状态", "全部"}
ARIA_STATE_ATTRIBUTES = {"aria-selected", "aria-pressed", "aria-checked"}
SELECTED_DATA_VALUES = {"true", "1", "active", "selected", "checked", "on", "pressed"}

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


def _announcement_main(page):
    """定位标题最近的内容 main，避免嵌套 main 中误取外层布局。"""
    heading = page.get_by_role("heading", name="公告消息", exact=True)
    return heading.locator("xpath=ancestor::main[1]")


def _category_button(main, category):
    return main.get_by_role("button", name=category, exact=True)


def _publish_entry(main):
    return main.get_by_role("button", name="+ 发布公告", exact=True)


def _filter_bar(main):
    """从全部分类定位同时包含分类和发布状态控件的最近容器。"""
    return _category_button(main, "全部").locator(
        "xpath=ancestor::*[.//*[@role='combobox'] or .//select][1]"
    )


def _status_control(main):
    """结构定位筛选栏 combobox，避免选择后 accessible name 改变。"""
    return _filter_bar(main).get_by_role("combobox").first


def _result_regions(main):
    """公告结果位于筛选栏之后；可能是公告列表/卡片或空态段落。"""
    return _filter_bar(main).locator("xpath=following-sibling::*")


def _open_announcements(page, base_url):
    with allure.step("步骤：以超级管理员登录态打开公告消息页"):
        page.goto(
            (base_url or DEFAULT_BASE_URL).rstrip("/") + ANNOUNCEMENTS_PATH,
            wait_until="commit",
            timeout=30000,
        )


def _assert_page_ready(page):
    with allure.step("断言：公告消息路由正确且页面标题可见"):
        expect(page).to_have_url(ANNOUNCEMENTS_URL, timeout=30000)
        expect(
            page.get_by_role("heading", name="公告消息", exact=True)
        ).to_be_visible(timeout=30000)


def _assert_page_and_controls(page, include_initial_status=True):
    main = _announcement_main(page)
    with allure.step("断言：发布入口可见且五个公告分类完整"):
        expect(_publish_entry(main)).to_be_visible()
        for category in CATEGORIES:
            expect(_category_button(main, category)).to_be_visible()

    if include_initial_status:
        with allure.step("断言：全部发布状态 combobox 可见"):
            expect(
                main.get_by_role("combobox", name="全部发布状态", exact=True)
            ).to_be_visible()


def _assert_results(main, context):
    """按实际条件接受公告内容或明确空态，不假定数量与固定公告字段。"""
    with allure.step(f"断言：{context}结果区展示公告内容或有效空态"):
        results = _result_regions(main)
        expect(results.first).to_be_visible(timeout=15000)

        empty = results.filter(has_text=EMPTY_STATE_TEXT)
        if empty.count():
            expect(empty.first).to_be_visible()
            allure.attach(
                EMPTY_STATE_TEXT,
                name=f"{context}结果形态",
                attachment_type=allure.attachment_type.TEXT,
            )
            return

        non_empty = results.filter(has_text=re.compile(r"\S"))
        expect(non_empty.first).to_be_visible(timeout=15000)
        content = "\n".join(
            text
            for index in range(non_empty.count())
            if (text := non_empty.nth(index).inner_text().strip())
        )
        assert content, f"{context}结果区既没有公告内容，也没有明确空态"
        allure.attach(
            content[:2000],
            name=f"{context}公告内容",
            attachment_type=allure.attachment_type.TEXT,
        )


def _selection_states(button):
    """只读取语义/数据状态属性，不用 class、焦点或颜色推断选中。"""
    return button.evaluate(
        """(element) => {
            const states = {};
            for (const name of [
                'aria-selected', 'aria-pressed', 'aria-checked',
                'data-state', 'data-active', 'data-selected'
            ]) {
                const value = element.getAttribute(name);
                if (value !== null) states[name] = value.trim().toLowerCase();
            }
            return states;
        }"""
    )


def _is_selected_state(name, value):
    if name in ARIA_STATE_ATTRIBUTES:
        return value == "true"
    return value in SELECTED_DATA_VALUES


def _wait_for_selected_states(page, button, timeout_ms=10000):
    """轮询真实 DOM 状态，返回最终属性快照；不断言、不伪造状态。"""
    deadline = time.monotonic() + timeout_ms / 1000
    states = {}
    while True:
        states = _selection_states(button)
        if any(_is_selected_state(name, value) for name, value in states.items()):
            return states
        if time.monotonic() >= deadline:
            return states
        page.wait_for_timeout(100)


def _assert_category_selected(main, category):
    with allure.step(f"断言：分类「{category}」真实选中且其它分类未选中"):
        button = _category_button(main, category)
        states = _wait_for_selected_states(button, main.page)
        selected = {
            name: value
            for name, value in states.items()
            if _is_selected_state(name, value)
        }
        assert selected, (
            f"分类「{category}」没有可识别的真实选中态；"
            f"实际状态属性={states or '无'}，不接受 class/焦点/颜色代替"
        )

        for other in CATEGORIES:
            if other == category:
                continue
            other_states = _selection_states(_category_button(main, other))
            assert not any(
                _is_selected_state(name, value)
                for name, value in other_states.items()
            ), f"分类「{other}」在「{category}」选中后仍为选中态：{other_states}"

        allure.attach(
            json.dumps(states, ensure_ascii=False),
            name=f"分类「{category}」真实状态属性",
            attachment_type=allure.attachment_type.TEXT,
        )


def _available_native_options(control):
    candidates = []
    options = control.locator("option")
    for index in range(options.count()):
        option = options.nth(index)
        label = option.inner_text().strip()
        if (
            label
            and label not in DEFAULT_STATUS_LABELS
            and not option.is_disabled()
            and option.get_attribute("disabled") is None
        ):
            candidates.append((index, label))
    return candidates


def _available_custom_options(listbox):
    candidates = []
    options = listbox.get_by_role("option")
    for index in range(options.count()):
        option = options.nth(index)
        label = option.inner_text().strip()
        if (
            label
            and label not in DEFAULT_STATUS_LABELS
            and not option.is_disabled()
            and option.get_attribute("aria-disabled") != "true"
        ):
            candidates.append((option, label))
    return candidates


def _select_non_default_status(page, main):
    """从实际 DOM 读取并选择非默认状态，不预设未实测的选项文案。"""
    control = _status_control(main)
    tag_name = control.evaluate("(element) => element.tagName.toLowerCase()")

    if tag_name == "select":
        with allure.step("步骤：读取原生发布状态下拉的实际选项"):
            candidates = _available_native_options(control)
        with allure.step("断言：发布状态至少有一个可用非默认选项"):
            assert candidates, "原生发布状态下拉没有可用的非默认选项"
        index, label = candidates[0]
        with allure.step(f"步骤：选择运行时发布状态「{label}」"):
            control.select_option(index=index)
        return {"kind": "native", "label": label}

    with allure.step("步骤：打开发布状态下拉并读取实际选项"):
        control.click()
        listbox = page.get_by_role("listbox").last
        listbox.wait_for(state="visible", timeout=10000)
        candidates = _available_custom_options(listbox)
    with allure.step("断言：发布状态至少有一个可用非默认选项"):
        assert candidates, "自定义发布状态下拉没有可用的非默认选项"
    option, label = candidates[0]
    with allure.step(f"步骤：选择运行时发布状态「{label}」"):
        option.click()
    return {"kind": "custom", "label": label}


@allure.epic("京算词元工厂")
@allure.feature("WSF-1042 超管公告消息")
@allure.story("页面与分类/状态控件")
@allure.title("WSF-1042-TC-001 页面与分类/状态控件")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag(
    "PR-1", "WSF-1042", "WSF-1042-TC-001", "web", "super-admin",
    "announcements", "read-only", "non-destructive",
)
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + ANNOUNCEMENTS_PATH, name="WSF-1042 公告消息")
@allure.description_html("""
<p><b>测试目的</b>：验证公告消息路由、标题、发布入口、五个分类、发布状态控件和动态结果区。</p>
<p><b>前置条件</b>：超级管理员登录；使用「50020-超级管理员」和 session 缓存登录态；不发布公告。</p>
<p><b>测试步骤</b>：独立 context 打开公告消息页，检查 URL、标题、发布入口、分类、状态控件和结果区。</p>
<p><b>断言点</b>：发布入口仅可见不点击；结果区为实际公告内容或暂时还没有公告消息，不固定数量。</p>
""")
def test_announcements_page_and_controls(super_admin_page, base_url):
    page = super_admin_page
    _open_announcements(page, base_url)
    _assert_page_ready(page)
    _assert_page_and_controls(page)
    _assert_results(_announcement_main(page), "默认全部公告")


@allure.epic("京算词元工厂")
@allure.feature("WSF-1042 超管公告消息")
@allure.story("分类切换与真实选中态")
@allure.title("WSF-1042-TC-002 分类切换、真实选中态与结果区")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag(
    "PR-1", "WSF-1042", "WSF-1042-TC-002", "web", "super-admin",
    "announcements", "category-filter", "non-destructive",
)
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + ANNOUNCEMENTS_PATH, name="WSF-1042 公告消息")
@allure.description_html("""
<p><b>测试目的</b>：逐个切换五个公告分类，验证真实 DOM 选中态及公告内容或有效空态。</p>
<p><b>前置条件</b>：超级管理员登录；公告数据可为空或不为空；不预置、不修改公告。</p>
<p><b>测试步骤</b>：依次点击全部、系统通知、系统告警、活动消息、用户消息，读取状态属性并检查结果区。</p>
<p><b>断言点</b>：aria-selected/aria-pressed 等真实状态证明目标分类选中，其它分类未选中；不固定公告数量。</p>
""")
def test_announcements_category_switching(super_admin_page, base_url):
    page = super_admin_page
    _open_announcements(page, base_url)
    _assert_page_ready(page)
    _assert_page_and_controls(page)
    main = _announcement_main(page)

    for category in CATEGORIES:
        with allure.step(f"步骤：切换到公告分类「{category}」"):
            _category_button(main, category).click()
        _assert_category_selected(main, category)
        _assert_results(main, f"分类「{category}」")

    with allure.step("断言：分类筛选后仍停留在公告消息路由"):
        expect(page).to_have_url(ANNOUNCEMENTS_URL, timeout=10000)


@allure.epic("京算词元工厂")
@allure.feature("WSF-1042 超管公告消息")
@allure.story("发布状态筛选与动态结果")
@allure.title("WSF-1042-TC-003 发布状态筛选及列表/空态")
@allure.severity(allure.severity_level.NORMAL)
@allure.tag(
    "PR-1", "WSF-1042", "WSF-1042-TC-003", "web", "super-admin",
    "announcements", "status-filter", "dynamic-data", "non-destructive",
)
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + ANNOUNCEMENTS_PATH, name="WSF-1042 公告消息")
@allure.description_html("""
<p><b>测试目的</b>：选择运行时发现的非默认发布状态，验证筛选值和筛选后的列表或有效空态。</p>
<p><b>前置条件</b>：超级管理员登录；发布状态控件提供可用非默认选项；不发布公告。</p>
<p><b>测试步骤</b>：读取原生或自定义下拉选项，选择第一个非默认状态，检查选中值和结果区。</p>
<p><b>断言点</b>：不硬编码未实测状态文案；所选值真实应用；结果区有公告内容或暂时还没有公告消息。</p>
""")
def test_announcements_status_filter(super_admin_page, base_url):
    page = super_admin_page
    _open_announcements(page, base_url)
    _assert_page_ready(page)
    _assert_page_and_controls(page)
    main = _announcement_main(page)

    selection = _select_non_default_status(page, main)
    label = selection["label"]
    with allure.step(f"断言：发布状态已应用为运行时选项「{label}」"):
        control = _status_control(main)
        if selection["kind"] == "native":
            expect(control.locator("option:checked")).to_have_text(label, exact=True)
        else:
            expect(control).to_contain_text(label, timeout=10000)

    _assert_results(main, f"发布状态「{label}」")
    with allure.step("断言：发布状态筛选后仍停留在公告消息路由"):
        expect(page).to_have_url(ANNOUNCEMENTS_URL, timeout=10000)

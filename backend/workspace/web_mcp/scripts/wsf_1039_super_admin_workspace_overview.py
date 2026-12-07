"""WSF-1039 超管控制台总览非破坏性自动化测试。

来源: 子功能 10075d5c-c421-45b8-ab0a-c4fd6c5167df (WSF-1039)。
前置: 数据集「50020-超级管理员」runtime_get 优先，本地 UTF-8-SIG 文件仓回退。
登录态: session 级 cached_login_state/TOKEN_FACTORY_LOGIN，probe_url=/workspace。
隔离: 每条用例独立 context/page，共享 storage_state，teardown 不登出。
安全: 只读页面、查询筛选和视图切换；管理后台仅断言可见，不点击。
数据: 选项、初始值、指标、图表和空态均从运行时 DOM 获取，不预置业务数据。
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
OVERVIEW_PATH = "/workspace/models"
OVERVIEW_URL = re.compile(r"/workspace/models(?:[?#].*)?$")
DATASET_NAME = "50020-超级管理员"
NAVIGATION_NAMES = ("总览", "模型广场", "API Key", "管理后台")
CORE_SECTION_NAMES = (
    "运营概览",
    "账户用量一览",
    "词元消耗趋势",
    "资源调用分布",
    "模型调用分析",
)
METRIC_LABELS = ("当日词元消耗", "本月词元消耗", "本月 API 调用次数")
ANALYSIS_VIEWS = ("调用趋势", "调用次数分布", "调用次数排行")
ARIA_STATE_ATTRIBUTES = {"aria-selected", "aria-pressed", "aria-checked"}
SELECTED_DATA_VALUES = {
    "true", "1", "active", "selected", "checked", "on", "pressed",
}
EMPTY_STATE_TEXT = re.compile(
    r"暂无|没有|无数据|未.*(?:数据|用量|调用)|no\s+data|empty|nothing",
    re.IGNORECASE,
)

_WEBTEST_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
_LOCAL_STORE_DIR = os.path.join(_WEBTEST_ROOT, ".runtime_store_fallback")


def _as_account(value):
    """归一运行时/本地 JSON 账号；不记录或输出凭证。"""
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
    """runtime_get 优先；异常或无有效值时回退本地文件仓。"""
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
    """每条用例独立 context/page；teardown 不调用登出接口或 UI。"""
    context = browser.new_context(
        base_url=(base_url or DEFAULT_BASE_URL).rstrip("/"),
        ignore_https_errors=True,
        storage_state=super_admin_state,
    )
    page = context.new_page()
    try:
        yield page
    finally:
        context.close()


def _overview_main(page):
    heading = page.get_by_role("heading", name="运营概览", exact=True)
    return heading.locator("xpath=ancestor::main[1]")


def _section_scope(main, heading_name):
    """定位 heading 的最近容器，仅用于不需要跨 sibling 的小范围控件。"""
    heading = main.get_by_role("heading", name=heading_name, exact=True)
    return heading.locator("xpath=ancestor::*[self::section or self::div][1]")


def _account_filter_scope(main):
    """企业控件与账户标题同容器；指标卡片是其后续 sibling。"""
    heading = main.get_by_role("heading", name="账户用量一览", exact=True)
    return heading.locator(
        "xpath=ancestor::*[self::section or self::div][.//*[@role='combobox']][1]"
    )


def _trend_filter_scope(main):
    """趋势控件容器；图表内容位于该容器的父级 sibling 区域。"""
    heading = main.get_by_role("heading", name="词元消耗趋势", exact=True)
    return heading.locator(
        "xpath=ancestor::*[self::section or self::div][.//*[@role='combobox']][1]"
    )


def _account_metrics_scope(main):
    """用三个稳定标签找到指标卡片的共同容器，避免只定位到企业筛选行。"""
    first_label = main.get_by_text("当日词元消耗", exact=True).first
    return first_label.locator(
        "xpath=ancestor::*[self::section or self::div]"
        "[.//*[normalize-space(.)='本月词元消耗']"
        " and .//*[normalize-space(.)='本月 API 调用次数']][1]"
    )


def _trend_content_scope(main):
    """趋势控件的父级包含后续图表 sibling，且不依赖 class。"""
    return _trend_filter_scope(main).locator("xpath=..")


def _analysis_scope(main):
    """分析 heading 与三个按钮的共同最近容器，包含按钮 sibling 区域。"""
    heading = main.get_by_role("heading", name="模型调用分析", exact=True)
    return heading.locator(
        "xpath=ancestor::*[self::section or self::div]"
        "[.//*[@role='button' and normalize-space(.)='调用趋势']"
        " and .//*[@role='button' and normalize-space(.)='调用次数分布']"
        " and .//*[@role='button' and normalize-space(.)='调用次数排行']][1]"
    )


def _analysis_content_regions(analysis):
    """只取按钮栏之后的视图 sibling，避免把按钮文本当作视图数据。"""
    first_button = analysis.get_by_role("button", name="调用趋势", exact=True)
    button_bar = first_button.locator(
        "xpath=ancestor::*[self::section or self::div]"
        "[.//*[@role='button' and normalize-space(.)='调用次数分布']"
        " and .//*[@role='button' and normalize-space(.)='调用次数排行']][1]"
    )
    return button_bar.locator("xpath=following-sibling::*")


def _named_combobox(scope, name):
    """优先可访问名称，回退到名称文本附近的 combobox；不依赖动态选项值。"""
    pattern = re.compile(rf"^{re.escape(name)}(?:$|\s|：|:)")
    control = scope.get_by_role("combobox", name=pattern)
    if control.count():
        return control.first
    control = scope.get_by_role("combobox")
    if control.count() == 1:
        return control.first
    marker = scope.get_by_text(name, exact=True)
    if marker.count():
        container = marker.first.locator("xpath=ancestor::*[self::div or self::section][1]")
        nearby = container.get_by_role("combobox")
        if nearby.count():
            return nearby.first
    return scope.get_by_role("combobox").first


def _open_overview(page, base_url):
    with allure.step("步骤：以超级管理员缓存登录态打开控制台总览"):
        page.goto(
            (base_url or DEFAULT_BASE_URL).rstrip("/") + OVERVIEW_PATH,
            wait_until="commit",
            timeout=30000,
        )


def _assert_overview_ready(page):
    with allure.step("断言：控制台总览路由正确且运营概览标题可见"):
        expect(page).to_have_url(OVERVIEW_URL, timeout=30000)
        expect(
            page.get_by_role("heading", name="运营概览", exact=True)
        ).to_be_visible(timeout=30000)


def _assert_navigation_and_core_sections(page):
    main = _overview_main(page)
    with allure.step("断言：四个导航入口可见，管理后台仅验证入口不点击"):
        for name in NAVIGATION_NAMES:
            expect(page.get_by_role("link", name=name, exact=True)).to_be_visible()

    with allure.step("断言：五个核心区块标题均可见"):
        for name in CORE_SECTION_NAMES:
            expect(main.get_by_role("heading", name=name, exact=True)).to_be_visible()


def _assert_dynamic_overview_content(page):
    main = _overview_main(page)
    with allure.step("断言：欢迎语和日期区域包含有效动态内容"):
        paragraphs = main.locator("p")
        expect(paragraphs.first).to_be_visible()
        expect(paragraphs.first).not_to_be_empty()
        if paragraphs.count() > 1:
            expect(paragraphs.nth(1)).not_to_be_empty()

    account_scope = _account_metrics_scope(main)
    with allure.step("断言：账户用量稳定标签及动态指标区域有效"):
        expect(account_scope).to_be_visible()
        for label_text in METRIC_LABELS:
            label = account_scope.get_by_text(label_text, exact=True)
            expect(label.first).to_be_visible()
            expect(label.first.locator("xpath=..")).not_to_be_empty()


def _control_tag_name(control):
    return control.evaluate("(element) => element.tagName.toLowerCase()")


def _read_native_options(control):
    """读取原生 select 的实际选项，返回索引、文案和值。"""
    options = control.locator("option")
    selected_value = control.input_value()
    result = []
    for index in range(options.count()):
        option = options.nth(index)
        label = " ".join(option.inner_text().split())
        value = option.get_attribute("value")
        disabled = option.is_disabled() or option.get_attribute("disabled") is not None
        result.append({
            "index": index,
            "label": label,
            "value": value,
            "disabled": disabled,
            "selected": value == selected_value if value is not None else False,
        })
    return {"kind": "native", "initial": selected_value, "options": result}


def _read_custom_options(page, control):
    """展开自定义 combobox，读取当前 listbox 的实际选项。"""
    with allure.step("步骤：展开自定义筛选并读取当前 listbox/option"):
        control.click()
        listbox = page.get_by_role("listbox").last
        listbox.wait_for(state="visible", timeout=10000)
        options = listbox.get_by_role("option")
        result = []
        for index in range(options.count()):
            option = options.nth(index)
            label = " ".join(option.inner_text().split())
            disabled = (
                option.is_disabled()
                or option.get_attribute("disabled") is not None
                or option.get_attribute("aria-disabled") == "true"
            )
            selected = option.get_attribute("aria-selected") == "true"
            result.append({
                "index": index,
                "label": label,
                "value": option.get_attribute("data-value"),
                "disabled": disabled,
                "selected": selected,
                "option": option,
            })
        initial = " ".join(control.inner_text().split())
        if not any(item["selected"] for item in result):
            # 某些实现只在触发器保留当前文案；仅用于排除当前项，不臆造默认选项。
            for item in result:
                if item["label"] and item["label"] in initial:
                    item["selected"] = True
                    break
    return {"kind": "custom", "initial": initial, "options": result, "listbox": listbox}


def _read_control_options(page, control):
    if _control_tag_name(control) == "select":
        with allure.step("步骤：读取原生 select 的实际选项和初始值"):
            return _read_native_options(control)
    return _read_custom_options(page, control)


def _usable_non_default_options(options):
    """只排除运行时识别出的初始项和禁用项，不预设任何业务文案。"""
    selected_labels = {
        item["label"] for item in options["options"] if item["selected"] and item["label"]
    }
    initial = options["initial"]
    candidates = []
    for item in options["options"]:
        if item["disabled"] or not item["label"]:
            continue
        if item["selected"] or item["label"] in selected_labels:
            continue
        if options["kind"] == "native" and item["value"] == initial:
            continue
        if options["kind"] == "custom" and item["label"] == initial:
            continue
        candidates.append(item)
    return candidates


def _close_custom_listbox(page, control):
    """只关闭当前筛选弹层，不点击其他业务入口。"""
    with allure.step("步骤：关闭当前自定义筛选弹层"):
        control.press("Escape")


def _assert_filter_result(page, main, control_name, selection):
    """验证筛选值和关联区域；允许动态数据或明确空态，不要求数值变化。"""
    with allure.step(f"断言：{control_name}筛选值和关联内容有效"):
        control = selection["control"]
        if selection["kind"] == "native" and selection.get("chosen"):
            chosen = selection["chosen"]
            if chosen["value"] is not None:
                expect(control).to_have_value(chosen["value"], timeout=10000)
            else:
                expect(control.locator("option:checked")).to_have_text(
                    chosen["label"], exact=True, timeout=10000
                )
        elif selection["kind"] == "custom" and selection.get("chosen"):
            expect(control).to_contain_text(selection["chosen"]["label"], timeout=10000)

        scope = (
            _account_metrics_scope(main)
            if control_name == "企业筛选"
            else _trend_content_scope(main)
        )
        expect(scope).to_be_visible(timeout=15000)
        expect(scope).not_to_be_empty()
        empty = scope.get_by_text(EMPTY_STATE_TEXT)
        if empty.count():
            expect(empty.first).to_be_visible()
        else:
            # 非空文本、图表、列表或表格均是可接受的动态结果形态。
            content = scope.locator("p, li, table, svg, canvas, [role='img']")
            if content.count():
                expect(content.first).to_be_visible()
            else:
                expect(scope).to_contain_text(re.compile(r"\S"), timeout=10000)


def _exercise_dynamic_filter(page, main, scope, control_name):
    """运行时读取并条件选择筛选项；无可切换项时只验证当前状态。"""
    control = _named_combobox(scope, control_name)
    with allure.step(f"断言：{control_name} combobox 可见且可用"):
        expect(control).to_be_visible()
        expect(control).to_be_enabled()

    options = _read_control_options(page, control)
    candidates = _usable_non_default_options(options)
    selection = {
        "control": control,
        "kind": options["kind"],
        "chosen": None,
    }

    if not candidates:
        with allure.step(f"步骤：{control_name}没有可切换的非默认项，记录动态分支且不硬选"):
            allure.attach(
                json.dumps({
                    "control": control_name,
                    "initial": options["initial"],
                    "option_count": len(options["options"]),
                    "branch": "no-non-default-option",
                }, ensure_ascii=False),
                name=f"{control_name}动态分支",
                attachment_type=allure.attachment_type.TEXT,
            )
        if options["kind"] == "custom":
            _close_custom_listbox(page, control)
        with allure.step(f"断言：{control_name}当前选项和关联区域仍有效"):
            expect(control).to_be_visible()
            expect(control).to_be_enabled()
        _assert_filter_result(page, main, control_name, selection)
        return

    chosen = candidates[0]
    selection["chosen"] = chosen
    with allure.step(f"步骤：选择{control_name}运行时非默认选项「{chosen['label']}」"):
        if options["kind"] == "native":
            if chosen["value"] is not None:
                control.select_option(value=chosen["value"])
            else:
                control.select_option(index=chosen["index"])
        else:
            chosen["option"].click()

    _assert_filter_result(page, main, control_name, selection)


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




def _assert_analysis_view_selected(analysis, selected_name):
    """使用 expect.poll 等待真实 DOM 状态，并验证三个视图互斥。"""
    buttons = {
        name: analysis.get_by_role("button", name=name, exact=True)
        for name in ANALYSIS_VIEWS
    }
    with allure.step(f"断言：视图「{selected_name}」真实选中且其它两个视图未选中"):
        target = buttons[selected_name]
        expect(target).to_be_visible()
        expect(target).to_be_enabled()
        expect.poll(
            lambda: any(
                _is_selected_state(name, value)
                for name, value in _selection_states(target).items()
            ),
            timeout=10000,
            message=f"视图「{selected_name}」未出现可识别真实选中态",
        ).to_be(True)
        target_states = _selection_states(target)
        assert any(
            _is_selected_state(name, value) for name, value in target_states.items()
        ), (
            f"视图「{selected_name}」没有可识别真实选中态；"
            f"实际状态属性={target_states or '无'}，不接受 class/焦点/颜色代替"
        )

        for other_name, other in buttons.items():
            if other_name == selected_name:
                continue
            expect.poll(
                lambda other=other: not any(
                    _is_selected_state(name, value)
                    for name, value in _selection_states(other).items()
                ),
                timeout=10000,
                message=f"视图「{other_name}」在「{selected_name}」选中后仍未取消选中",
            ).to_be(True)
            other_states = _selection_states(other)
            assert not any(
                _is_selected_state(name, value)
                for name, value in other_states.items()
            ), f"视图「{other_name}」在「{selected_name}」选中后仍为选中态：{other_states}"

        allure.attach(
            json.dumps(target_states, ensure_ascii=False),
            name=f"视图「{selected_name}」真实状态属性",
            attachment_type=allure.attachment_type.TEXT,
        )


def _assert_analysis_view_content(analysis, view_name):
    with allure.step(f"断言：视图「{view_name}」展示有效动态内容或明确空态"):
        regions = _analysis_content_regions(analysis)
        expect(regions.first).to_be_visible(timeout=15000)
        expect(regions.first).not_to_be_empty()
        empty = regions.get_by_text(EMPTY_STATE_TEXT)
        if empty.count():
            expect(empty.first).to_be_visible()
            return
        content = regions.locator("p, li, table, svg, canvas, [role='img']")
        if content.count():
            expect(content.first).to_be_visible()
        else:
            expect(regions.first).to_contain_text(re.compile(r"\S"), timeout=10000)


@allure.epic("京算词元工厂")
@allure.feature("WSF-1039 超管控制台总览")
@allure.story("页面导航与核心区块")
@allure.title("WSF-1039-TC-001 页面导航与核心区块")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag(
    "PR-1", "WSF-1039", "WSF-1039-TC-001", "web", "super-admin",
    "workspace-overview", "non-destructive",
)
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + OVERVIEW_PATH, name="WSF-1039 超管控制台总览")
@allure.description_html("""
<p><b>测试目的</b>：验证超级管理员只读访问控制台总览，导航入口、核心区块和动态指标完整。</p>
<p><b>前置条件</b>：超级管理员登录；凭证来自「50020-超级管理员」，session 缓存登录态；每用例独立 context。</p>
<p><b>测试步骤</b>：打开 /workspace/models，检查 URL、四个导航、五个核心区块、欢迎语/日期和指标区域。</p>
<p><b>断言点</b>：管理后台仅可见不点击；动态区域非空且结构有效，不固定用户名、日期、金额或数值。</p>
""")
def test_workspace_navigation_and_core_sections(super_admin_page, base_url):
    page = super_admin_page
    _open_overview(page, base_url)
    _assert_overview_ready(page)
    _assert_navigation_and_core_sections(page)
    _assert_dynamic_overview_content(page)


@allure.epic("京算词元工厂")
@allure.feature("WSF-1039 超管控制台总览")
@allure.story("企业筛选与趋势时间范围")
@allure.title("WSF-1039-TC-002 企业筛选与趋势时间范围")
@allure.severity(allure.severity_level.NORMAL)
@allure.tag(
    "PR-1", "WSF-1039", "WSF-1039-TC-002", "web", "super-admin",
    "workspace-overview", "filters", "dynamic-data", "non-destructive",
)
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + OVERVIEW_PATH, name="WSF-1039 超管控制台总览")
@allure.description_html("""
<p><b>测试目的</b>：验证企业筛选和趋势时间范围控件及运行时动态选项，条件选择后检查真实选中值和关联内容。</p>
<p><b>前置条件</b>：超级管理员登录；选项和初始值从 DOM 获取；允许无可切换项，不创建或修改业务数据。</p>
<p><b>测试步骤</b>：读取原生/自定义下拉选项，存在非默认项则选择并验证，否则记录分支；检查关联内容或空态。</p>
<p><b>断言点</b>：控件可见可用，所选值真实应用，内容或空态有效，URL 保持 /workspace/models，不要求数值变化。</p>
""")
def test_workspace_enterprise_and_trend_filters(super_admin_page, base_url):
    page = super_admin_page
    _open_overview(page, base_url)
    _assert_overview_ready(page)
    main = _overview_main(page)
    account_scope = _account_filter_scope(main)
    trend_scope = _trend_filter_scope(main)

    _exercise_dynamic_filter(page, main, account_scope, "企业筛选")
    _exercise_dynamic_filter(page, main, trend_scope, "趋势时间范围")

    with allure.step("断言：企业筛选和趋势时间范围操作后仍停留在控制台总览"):
        expect(page).to_have_url(OVERVIEW_URL, timeout=10000)


@allure.epic("京算词元工厂")
@allure.feature("WSF-1039 超管控制台总览")
@allure.story("三个模型调用分析视图切换")
@allure.title("WSF-1039-TC-003 三个模型调用分析视图切换")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag(
    "PR-1", "WSF-1039", "WSF-1039-TC-003", "web", "super-admin",
    "workspace-overview", "analysis-tabs", "dynamic-data", "non-destructive",
)
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + OVERVIEW_PATH, name="WSF-1039 超管控制台总览")
@allure.description_html("""
<p><b>测试目的</b>：依次切换调用趋势、调用次数分布、调用次数排行，验证真实 DOM 互斥选中态和动态内容/空态。</p>
<p><b>前置条件</b>：超级管理员登录；模型调用分析区块存在；三个视图允许有数据或为空，不预置数据。</p>
<p><b>测试步骤</b>：逐个点击三个 button，读取 aria/data 状态属性并检查当前视图内容。</p>
<p><b>断言点</b>：目标真实选中、其它两个未选中；无真实状态则失败诊断；不使用 class/焦点/颜色代替。</p>
""")
def test_workspace_analysis_view_switching(super_admin_page, base_url):
    page = super_admin_page
    _open_overview(page, base_url)
    _assert_overview_ready(page)
    main = _overview_main(page)
    analysis = _analysis_scope(main)

    with allure.step("断言：模型调用分析区块和三个视图按钮可见可用"):
        expect(main.get_by_role("heading", name="模型调用分析", exact=True)).to_be_visible()
        expect(analysis).to_be_visible()
        for name in ANALYSIS_VIEWS:
            button = analysis.get_by_role("button", name=name, exact=True)
            expect(button).to_be_visible()
            expect(button).to_be_enabled()

    for view_name in ANALYSIS_VIEWS:
        with allure.step(f"步骤：切换到模型调用分析视图「{view_name}」"):
            analysis.get_by_role("button", name=view_name, exact=True).click()
        _assert_analysis_view_selected(analysis, view_name)
        _assert_analysis_view_content(analysis, view_name)

    with allure.step("断言：三个分析视图切换后仍停留在控制台总览"):
        expect(page).to_have_url(OVERVIEW_URL, timeout=10000)

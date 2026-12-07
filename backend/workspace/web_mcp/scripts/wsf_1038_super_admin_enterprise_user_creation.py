"""WSF-1038 超管企业用户创建：默认表单、企业动态字段及非破坏关闭。

来源: 子功能 febc4310-d50d-4ef4-8d35-7dbdabc071a0 (WSF-1038)
前置: 超级管理员登录；数据集「50020-超级管理员」runtime_get 优先、本地文件仓回退。
登录态: session 级 cached_login_state/TOKEN_FACTORY_LOGIN，probe_url=/workspace。
隔离: 每条用例独立 context/page，共享 storage_state，teardown 不登出。
安全: 不点击保存、不提交空表单、不创建有效账号、不调用写 API。
范围: 仅验证已实测控件、角色值和动态字段，不臆造校验文案或企业状态选项。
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
MEMBERS_PATH = "/members"
MEMBERS_URL = re.compile(r"/members(?:[?#].*)?$")
DATASET_NAME = "50020-超级管理员"
ROLE_OPTIONS = ("平台管理员", "企业用户", "普通用户")
COMMON_FIELDS = ("登录用户名", "显示名称", "密码")
DIALOG_BUTTONS = ("关闭", "保存", "Close")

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


def _members_main(page):
    """定位用户管理标题最近的内容 main，避免嵌套 main 中误取外层布局。"""
    heading = page.get_by_role("heading", name="后台用户管理", exact=True)
    return heading.locator("xpath=ancestor::main[1]")


def _new_user_dialog(page):
    return page.get_by_role("dialog", name="新建用户", exact=True)


def _role_combobox(dialog):
    return dialog.get_by_role("combobox", name="角色", exact=True)


def _open_members(page, base_url):
    with allure.step("步骤：以超级管理员登录态打开用户管理"):
        page.goto(
            (base_url or DEFAULT_BASE_URL).rstrip("/") + MEMBERS_PATH,
            wait_until="commit",
            timeout=30000,
        )


def _assert_members_ready(page):
    main = _members_main(page)
    with allure.step("断言：用户管理路由、标题、添加入口和当前用户表格可见"):
        expect(page).to_have_url(MEMBERS_URL, timeout=30000)
        expect(
            page.get_by_role("heading", name="后台用户管理", exact=True)
        ).to_be_visible(timeout=30000)
        expect(
            main.get_by_role("button", name="+ 添加用户", exact=True)
        ).to_be_visible(timeout=15000)
        expect(main.get_by_role("table").first).to_be_visible(timeout=15000)


def _open_new_user_dialog(page):
    with allure.step("步骤：点击 + 添加用户打开新建用户弹窗"):
        _members_main(page).get_by_role(
            "button", name="+ 添加用户", exact=True
        ).click()
    with allure.step("断言：新建用户 dialog 可见"):
        expect(_new_user_dialog(page)).to_be_visible(timeout=15000)


def _close_dialog(dialog, button_name):
    with allure.step(f"步骤：点击实际存在的{button_name}按钮关闭弹窗，不保存不提交"):
        dialog.get_by_role("button", name=button_name, exact=True).click()
    with allure.step("断言：新建用户弹窗已关闭"):
        expect(dialog).not_to_be_visible(timeout=10000)


def _normalized_text(locator):
    return " ".join(locator.inner_text().split())


def _table_baseline(main):
    table = main.get_by_role("table").first
    rows = table.get_by_role("row")
    return {
        "table": _normalized_text(table),
        "rows": [_normalized_text(rows.nth(index)) for index in range(rows.count())],
    }


def _assert_role_options(page, dialog):
    with allure.step("步骤：展开角色下拉读取实际选项"):
        _role_combobox(dialog).click()
        listbox = page.get_by_role("listbox").last
        listbox.wait_for(state="visible", timeout=10000)
        options = listbox.get_by_role("option")

    with allure.step("断言：角色选项仅为平台管理员、企业用户和禁用的普通用户"):
        expect(options).to_have_count(len(ROLE_OPTIONS))
        for role_name in ROLE_OPTIONS:
            option = options.filter(has_text=re.compile(rf"^{re.escape(role_name)}$"))
            expect(option).to_have_count(1)
            expect(option.first).to_be_visible()
            if role_name == "普通用户":
                expect(option.first).to_be_disabled()
            else:
                expect(option.first).to_be_enabled()
        expect(
            options.filter(has_text=re.compile(r"^超级管理员$"))
        ).to_have_count(0)

    with allure.step("步骤：收起角色下拉，不选择或提交任何账号资料"):
        _role_combobox(dialog).click()


def _assert_default_platform_admin_form(dialog):
    with allure.step("断言：默认角色为平台管理员且隐藏值为 platform_admin"):
        expect(_role_combobox(dialog)).to_contain_text("平台管理员")
        expect(
            dialog.get_by_display_value("platform_admin", exact=True)
        ).to_have_value("platform_admin")

    with allure.step("断言：公共字段、密码 placeholder、状态单选和实际按钮完整可见"):
        for field_name in COMMON_FIELDS:
            expect(
                dialog.get_by_role("textbox", name=field_name, exact=True)
            ).to_be_visible()
        expect(
            dialog.get_by_placeholder("输入密码（8-20 个字符）", exact=True)
        ).to_be_visible()
        for status_name in ("启用", "禁用"):
            expect(
                dialog.get_by_role("radio", name=status_name, exact=True)
            ).to_be_visible()
        for button_name in DIALOG_BUTTONS:
            expect(
                dialog.get_by_role("button", name=button_name, exact=True)
            ).to_be_visible()


def _assert_enterprise_fields(dialog):
    with allure.step("断言：企业用户角色隐藏值已切换为 enterprise_admin"):
        expect(_role_combobox(dialog)).to_contain_text("企业用户")
        expect(
            dialog.get_by_display_value("enterprise_admin", exact=True)
        ).to_have_value("enterprise_admin")

    with allure.step("断言：企业名称、企业编码、企业状态控件和备注动态可见"):
        for field_name in ("企业名称", "企业编码", "备注"):
            expect(
                dialog.get_by_role("textbox", name=field_name, exact=True)
            ).to_be_visible()
        # 实测企业状态 radiogroup 位于公共状态之前；不断言未实测的选项或默认选中态。
        expect(dialog.get_by_role("radiogroup").first).to_be_visible()

    with allure.step("断言：企业动态字段 placeholder 与实测文本一致"):
        for placeholder in ("输入企业名称", "输入企业编码", "可选"):
            expect(
                dialog.get_by_placeholder(placeholder, exact=True)
            ).to_be_visible()


@allure.epic("京算词元工厂")
@allure.feature("WSF-1038 超管企业用户创建")
@allure.story("默认平台管理员表单与角色选项")
@allure.title("WSF-1038-TC-001 新建用户角色选项与默认平台管理员表单")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag(
    "PR-1", "WSF-1038", "WSF-1038-TC-001", "web", "super-admin",
    "enterprise-user", "non-destructive",
)
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + MEMBERS_PATH, name="WSF-1038 用户管理")
@allure.description_html("""
<p><b>测试目的</b>：验证新建用户弹窗的默认平台管理员角色、隐藏值、公共字段、状态控件、实际按钮及角色选项。</p>
<p><b>前置条件</b>：超级管理员登录；使用「50020-超级管理员」和 session 缓存登录态；不创建或提交用户。</p>
<p><b>测试步骤</b>：独立 context 打开 /members，点击 + 添加用户，检查默认表单并展开角色下拉，最后使用关闭收尾。</p>
<p><b>断言点</b>：platform_admin 正确；平台管理员/企业用户可用、普通用户禁用、无超级管理员；保存仅可见不点击。</p>
""")
def test_new_user_default_platform_admin_form(super_admin_page, base_url):
    page = super_admin_page
    _open_members(page, base_url)
    _assert_members_ready(page)
    _open_new_user_dialog(page)
    dialog = _new_user_dialog(page)
    _assert_default_platform_admin_form(dialog)
    _assert_role_options(page, dialog)
    _close_dialog(dialog, "关闭")


@allure.epic("京算词元工厂")
@allure.feature("WSF-1038 超管企业用户创建")
@allure.story("企业用户动态字段")
@allure.title("WSF-1038-TC-002 切换企业用户验证动态字段与隐藏值")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag(
    "PR-1", "WSF-1038", "WSF-1038-TC-002", "web", "super-admin",
    "enterprise-user", "non-destructive",
)
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + MEMBERS_PATH, name="WSF-1038 用户管理")
@allure.description_html("""
<p><b>测试目的</b>：验证切换企业用户后的角色隐藏值及企业名称、企业编码、企业状态控件和备注动态字段。</p>
<p><b>前置条件</b>：超级管理员登录；新建用户弹窗可打开；不填写有效账号资料，不保存或提交。</p>
<p><b>测试步骤</b>：打开 /members 的新建用户弹窗，选择企业用户，检查动态字段和 placeholder，使用 Close 关闭。</p>
<p><b>断言点</b>：隐藏值为 enterprise_admin；动态字段及已实测 placeholder 可见；不臆造企业状态选项或校验文案。</p>
""")
def test_new_user_enterprise_dynamic_fields(super_admin_page, base_url):
    page = super_admin_page
    _open_members(page, base_url)
    _assert_members_ready(page)
    _open_new_user_dialog(page)
    dialog = _new_user_dialog(page)

    with allure.step("步骤：展开角色下拉并选择企业用户"):
        _role_combobox(dialog).click()
        listbox = page.get_by_role("listbox").last
        listbox.wait_for(state="visible", timeout=10000)
        listbox.get_by_role("option", name="企业用户", exact=True).click()

    _assert_enterprise_fields(dialog)
    _close_dialog(dialog, "Close")


@allure.epic("京算词元工厂")
@allure.feature("WSF-1038 超管企业用户创建")
@allure.story("关闭弹窗不提交不新增")
@allure.title("WSF-1038-TC-003 关闭不提交且不新增数据")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag(
    "PR-1", "WSF-1038", "WSF-1038-TC-003", "web", "super-admin",
    "enterprise-user", "non-destructive",
)
@allure.owner("Web QA")
@allure.link(DEFAULT_BASE_URL + MEMBERS_PATH, name="WSF-1038 用户管理")
@allure.description_html("""
<p><b>测试目的</b>：验证关闭新建用户弹窗不会提交表单或新增用户，并保持用户管理路由和当前列表不变。</p>
<p><b>前置条件</b>：超级管理员登录；当前用户列表可读取；不输入资料、不点击保存、不提交空表单。</p>
<p><b>测试步骤</b>：打开 /members 记录表格及数据行基线，打开弹窗后直接点击关闭，再读取相同基线。</p>
<p><b>断言点</b>：dialog 消失、URL 仍为 /members、表格文本和数据行文本完全相等，未出现新增账号。</p>
""")
def test_new_user_close_without_submission(super_admin_page, base_url):
    page = super_admin_page
    _open_members(page, base_url)
    _assert_members_ready(page)
    main = _members_main(page)

    with allure.step("步骤：记录打开弹窗前的当前用户表格和数据行基线"):
        baseline = _table_baseline(main)

    _open_new_user_dialog(page)
    dialog = _new_user_dialog(page)
    _close_dialog(dialog, "关闭")

    with allure.step("断言：关闭后仍在用户管理路由且列表基线完全不变"):
        expect(page).to_have_url(MEMBERS_URL, timeout=10000)
        expect(main.get_by_role("table").first).to_be_visible(timeout=10000)
        current = _table_baseline(main)
        assert current == baseline, (
            "关闭新建用户弹窗前后用户列表发生变化："
            f"before={baseline!r}, after={current!r}"
        )

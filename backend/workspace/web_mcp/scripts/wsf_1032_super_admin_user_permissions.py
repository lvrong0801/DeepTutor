"""WSF-1032 超管用户与平台管理员权限自动化测试。

来源: 子功能 76258465-3f32-4eb2-be28-b69d1d989783 (WSF-1032)
站点: http://10.99.135.249:50020/members
前置: 超级管理员登录；凭证从 PR-1 Web 数据集「50020-超级管理员」读取。
安全边界: 不保存修改，不点击禁用确认的「确定」，不改变任何存量账号。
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
MEMBERS_URL = re.compile(r"/members(?:[?#].*)?$")
DATASET_NAME = "50020-超级管理员"
_WEBTEST_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
_LOCAL_STORE_DIR = os.path.join(_WEBTEST_ROOT, ".runtime_store_fallback")


def _load_super_admin():
    """优先读运行时仓，失败时读本地文件仓；脚本不保存账号或密码。"""
    try:
        value = runtime_get(DATASET_NAME)
        if isinstance(value, str):
            value = json.loads(value)
        if isinstance(value, dict) and value.get("username") and value.get("password"):
            return value
    except Exception:
        pass

    safe_name = DATASET_NAME.replace("/", "_").replace("\\", "_")
    fallback_path = os.path.join(_LOCAL_STORE_DIR, safe_name + ".json")
    try:
        with open(fallback_path, encoding="utf-8-sig") as file:
            value = json.load(file)
        if isinstance(value, dict) and value.get("username") and value.get("password"):
            return value
    except Exception:
        pass

    pytest.fail("未找到超级管理员凭证，请检查 Web 数据集「50020-超级管理员」及本地回退仓")


@pytest.fixture(scope="session")
def super_admin_state(browser, base_url):
    """按站点和账号缓存登录态；probe_url 使用已验证的 /workspace。"""
    account = _load_super_admin()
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
    """每用例创建独立 context/page，teardown 关闭 context，共享缓存不登出。"""
    context = browser.new_context(
        base_url=base_url or DEFAULT_BASE_URL,
        ignore_https_errors=True,
        storage_state=super_admin_state,
    )
    page = context.new_page()
    yield page
    context.close()


def _goto_members(page, base_url):
    page.goto((base_url or DEFAULT_BASE_URL).rstrip("/") + "/members")
    page.wait_for_load_state("networkidle")


def _super_admin_row(page):
    return page.get_by_role("row").filter(
        has=page.get_by_role("cell", name="admin", exact=True)
    )


def _platform1_row(page):
    # 按要求精确过滤 platform1，避免与 platform 行混淆。
    return page.get_by_role("row").filter(has_text="platform1")


def _platform_row(page):
    # platform 是 platform1 的子串，必须用精确单元格再过滤所在行。
    return page.get_by_role("row").filter(
        has=page.get_by_role("cell", name="platform", exact=True)
    )


@allure.epic("京算词元工厂/企业用户全生命周期管理")
@allure.feature("WSF-1032 超管用户与平台管理员权限")
@allure.story("三 Tab 与超管列表")
@allure.title("WSF-1032-TC-001 三 Tab 与超管列表")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag("WSF-1032-TC-001", "web", "super-admin", "members", "non-destructive")
@allure.description_html("""
<p><b>测试目的</b>：验证超管默认进入超级管理员 Tab，可切换超级管理员、平台管理员、企业用户三类视图，且超管列表仅提供查看操作。</p>
<p><b>前置条件</b>：使用数据集「50020-超级管理员」完成超级管理员登录；存量 admin 账号为启用状态。</p>
<p><b>测试步骤</b>：1) 打开 /members 2) 检查三个 Tab、默认选中项和 admin 行 3) 依次切换平台管理员、企业用户、超级管理员 Tab。</p>
<p><b>断言点</b>：URL、三个 Tab、默认超级管理员、Admin User/admin/启用、操作仅查看，以及三个 Tab 均可切换。</p>
""")
def test_three_tabs_and_super_admin_list(super_admin_page, base_url):
    page = super_admin_page

    with allure.step("步骤1：打开用户管理页面 /members"):
        _goto_members(page, base_url)

    with allure.step("断言：当前为用户管理页面且三个用户类型 Tab 完整"):
        expect(page).to_have_url(MEMBERS_URL, timeout=15000)
        expect(page.get_by_role("heading", name="后台用户管理", exact=True)).to_be_visible()
        tablist = page.get_by_role("tablist", name="用户类型", exact=True)
        expect(tablist).to_be_visible()
        expect(tablist.get_by_role("tab")).to_have_count(3)
        for tab_name in ("超级管理员", "平台管理员", "企业用户"):
            expect(tablist.get_by_role("tab", name=tab_name, exact=True)).to_be_visible()

    with allure.step("断言：默认选中超级管理员且 admin 列表数据和只读操作正确"):
        expect(page.get_by_role("tab", name="超级管理员", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        row = _super_admin_row(page)
        expect(row).to_be_visible(timeout=15000)
        expect(row.get_by_text("Admin User", exact=True)).to_be_visible()
        expect(row.get_by_role("cell", name="admin", exact=True)).to_be_visible()
        expect(row.get_by_role("cell", name="启用", exact=True)).to_be_visible()
        expect(row.get_by_role("button", name="查看", exact=True)).to_be_visible()
        expect(row.get_by_role("button")).to_have_count(1)
        expect(row.get_by_role("button", name="编辑", exact=True)).to_have_count(0)
        expect(row.get_by_role("button", name="禁用", exact=True)).to_have_count(0)
        expect(row.get_by_role("button", name="启用", exact=True)).to_have_count(0)

    with allure.step("步骤2：切换到平台管理员 Tab"):
        page.get_by_role("tab", name="平台管理员", exact=True).click()

    with allure.step("断言：平台管理员 Tab 已选中且对应列表已加载"):
        expect(page.get_by_role("tab", name="平台管理员", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(_platform1_row(page)).to_be_visible(timeout=15000)

    with allure.step("步骤3：切换到企业用户 Tab"):
        page.get_by_role("tab", name="企业用户", exact=True).click()

    with allure.step("断言：企业用户 Tab 已选中且企业列表已加载"):
        expect(page.get_by_role("tab", name="企业用户", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(page.get_by_role("columnheader", name="企业", exact=True)).to_be_visible(timeout=15000)

    with allure.step("步骤4：重新切换到超级管理员 Tab"):
        page.get_by_role("tab", name="超级管理员", exact=True).click()

    with allure.step("断言：超级管理员视图恢复且 admin 行仍只读"):
        expect(page.get_by_role("tab", name="超级管理员", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(_super_admin_row(page)).to_be_visible(timeout=15000)
        expect(_super_admin_row(page).get_by_role("button", name="查看", exact=True)).to_be_visible()
        expect(_super_admin_row(page).get_by_role("button")).to_have_count(1)


@allure.epic("京算词元工厂/企业用户全生命周期管理")
@allure.feature("WSF-1032 超管用户与平台管理员权限")
@allure.story("超管只读详情")
@allure.title("WSF-1032-TC-002 超管只读详情")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag("WSF-1032-TC-002", "web", "super-admin", "read-only", "non-destructive")
@allure.description_html("""
<p><b>测试目的</b>：验证超管查看用户弹窗展示正确角色和账号信息，所有资料及状态字段均不可编辑。</p>
<p><b>前置条件</b>：超级管理员登录；默认超级管理员 Tab 存在 Admin User/admin 启用账号。</p>
<p><b>测试步骤</b>：1) 打开 /members 2) 点击 admin 行「查看」3) 检查只读字段和按钮 4) 点击「关闭」。</p>
<p><b>断言点</b>：角色为超级管理员；角色、登录用户名、显示名称、密码、状态、备注均禁用；无保存操作；关闭后列表不变。</p>
""")
def test_super_admin_read_only_detail(super_admin_page, base_url):
    page = super_admin_page

    with allure.step("步骤1：打开用户管理页面 /members"):
        _goto_members(page, base_url)

    with allure.step("步骤2：打开 admin 行的查看用户弹窗"):
        _super_admin_row(page).get_by_role("button", name="查看", exact=True).click()

    dialog = page.get_by_role("dialog", name="查看用户", exact=True)
    with allure.step("断言：查看用户弹窗打开且页面路由保持不变"):
        expect(dialog).to_be_visible(timeout=10000)
        expect(page).to_have_url(MEMBERS_URL)

    with allure.step("断言：角色、登录用户名和显示名称正确且全部禁用"):
        role = dialog.get_by_display_value("超级管理员", exact=True)
        username = dialog.get_by_role("textbox", name="登录用户名", exact=True)
        display_name = dialog.get_by_role("textbox", name="显示名称", exact=True)
        expect(role).to_be_visible()
        expect(role).to_be_disabled()
        expect(username).to_be_disabled()
        expect(username).to_have_value("admin")
        expect(display_name).to_be_disabled()
        expect(display_name).to_have_value("Admin User")

    with allure.step("断言：密码、启用/禁用状态和备注均为只读"):
        password = dialog.get_by_role("textbox", name="密码", exact=True)
        enabled = dialog.get_by_role("radio", name="启用", exact=True)
        disabled = dialog.get_by_role("radio", name="禁用", exact=True)
        remark = dialog.get_by_role("textbox", name="备注", exact=True)
        expect(password).to_be_disabled()
        expect(password).to_have_value("••••••••")
        expect(enabled).to_be_disabled()
        expect(enabled).to_be_checked()
        expect(disabled).to_be_disabled()
        expect(remark).to_be_disabled()
        expect(remark).to_have_attribute("placeholder", "管理员备注（仅管理员可见）")

    with allure.step("断言：详情仅提供关闭入口且没有保存按钮"):
        expect(dialog.get_by_role("button", name="关闭", exact=True)).to_be_visible()
        expect(dialog.get_by_role("button", name="Close", exact=True)).to_be_visible()
        expect(dialog.get_by_role("button", name="保存", exact=True)).to_have_count(0)

    with allure.step("步骤3：点击关闭，不修改任何字段"):
        dialog.get_by_role("button", name="关闭", exact=True).click()

    with allure.step("断言：弹窗关闭且 admin 行仍为启用、仅可查看"):
        expect(dialog).to_have_count(0)
        row = _super_admin_row(page)
        expect(row.get_by_role("cell", name="启用", exact=True)).to_be_visible()
        expect(row.get_by_role("button", name="查看", exact=True)).to_be_visible()
        expect(row.get_by_role("button")).to_have_count(1)


@allure.epic("京算词元工厂/企业用户全生命周期管理")
@allure.feature("WSF-1032 超管用户与平台管理员权限")
@allure.story("平台管理员编辑表单打开关闭")
@allure.title("WSF-1032-TC-003 平台管理员编辑表单打开关闭")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag("WSF-1032-TC-003", "web", "platform-admin", "edit-form", "non-destructive")
@allure.description_html("""
<p><b>测试目的</b>：验证超管可打开平台管理员编辑表单，字段权限和提示正确；只打开并关闭，不保存修改。</p>
<p><b>前置条件</b>：超级管理员登录；platform1/platform 均为存量的启用平台管理员账号。</p>
<p><b>测试步骤</b>：1) 进入平台管理员 Tab 2) 检查两行操作入口 3) 打开 platform1 编辑弹窗 4) 检查表单 5) 点击「关闭」。</p>
<p><b>断言点</b>：两行均有编辑/查看/禁用；角色和登录用户名禁用；显示名称可编辑；密码留空不修改；状态、备注和按钮正确；不点击保存。</p>
""")
def test_platform_admin_edit_form_open_and_close(super_admin_page, base_url):
    page = super_admin_page

    with allure.step("步骤1：打开用户管理并进入平台管理员 Tab"):
        _goto_members(page, base_url)
        page.get_by_role("tab", name="平台管理员", exact=True).click()

    with allure.step("断言：platform1 与 platform 行均显示编辑、查看、禁用入口"):
        expect(page.get_by_role("tab", name="平台管理员", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(page).to_have_url(MEMBERS_URL)
        for row in (_platform1_row(page), _platform_row(page)):
            expect(row).to_be_visible(timeout=15000)
            expect(row.get_by_role("cell", name="启用", exact=True)).to_be_visible()
            for action in ("编辑", "查看", "禁用"):
                expect(row.get_by_role("button", name=action, exact=True)).to_be_visible()

    with allure.step("步骤2：重新定位 platform1 行并打开编辑用户弹窗"):
        _platform1_row(page).get_by_role("button", name="编辑", exact=True).click()

    dialog = page.get_by_role("dialog", name="编辑用户", exact=True)
    with allure.step("断言：编辑弹窗打开，角色和登录用户名禁用且值正确"):
        expect(dialog).to_be_visible(timeout=10000)
        role = dialog.get_by_display_value("平台管理员", exact=True)
        username = dialog.get_by_role("textbox", name="登录用户名", exact=True)
        expect(role).to_be_disabled()
        expect(username).to_be_disabled()
        expect(username).to_have_value("platform1")

    with allure.step("断言：显示名称可编辑，密码留空则不修改且当前为空"):
        display_name = dialog.get_by_role("textbox", name="显示名称", exact=True)
        password = dialog.get_by_role("textbox", name="密码", exact=True)
        expect(display_name).to_be_editable()
        expect(display_name).to_have_value("平台管理员1")
        expect(password).to_be_editable()
        expect(password).to_have_attribute("placeholder", "留空则不修改")
        expect(password).to_have_value("")

    with allure.step("断言：状态可编辑且当前启用，备注提示和管理员按钮完整"):
        enabled = dialog.get_by_role("radio", name="启用", exact=True)
        disabled = dialog.get_by_role("radio", name="禁用", exact=True)
        remark = dialog.get_by_role("textbox", name="备注", exact=True)
        expect(enabled).to_be_enabled()
        expect(enabled).to_be_checked()
        expect(disabled).to_be_enabled()
        expect(remark).to_be_editable()
        expect(remark).to_have_attribute("placeholder", "管理员备注（仅管理员可见）")
        expect(dialog.get_by_role("button", name="关闭", exact=True)).to_be_visible()
        expect(dialog.get_by_role("button", name="保存", exact=True)).to_be_visible()
        expect(dialog.get_by_role("button", name="Close", exact=True)).to_be_visible()

    with allure.step("步骤3：不填写或修改任何内容，点击关闭而非保存"):
        dialog.get_by_role("button", name="关闭", exact=True).click()

    with allure.step("断言：弹窗关闭且 platform1 的显示名称、状态和操作未变化"):
        expect(dialog).to_have_count(0)
        row = _platform1_row(page)
        expect(row.get_by_text("平台管理员1", exact=True)).to_be_visible()
        expect(row.get_by_role("cell", name="platform1", exact=True)).to_be_visible()
        expect(row.get_by_role("cell", name="启用", exact=True)).to_be_visible()
        expect(row.get_by_role("button", name="编辑", exact=True)).to_be_visible()
        expect(row.get_by_role("button", name="禁用", exact=True)).to_be_visible()


@allure.epic("京算词元工厂/企业用户全生命周期管理")
@allure.feature("WSF-1032 超管用户与平台管理员权限")
@allure.story("禁用确认取消")
@allure.title("WSF-1032-TC-004 禁用确认取消")
@allure.severity(allure.severity_level.CRITICAL)
@allure.tag("WSF-1032-TC-004", "web", "platform-admin", "cancel-disable", "non-destructive")
@allure.description_html("""
<p><b>测试目的</b>：验证禁用 platform1 前的确认标题、账号标识、后果提示和按钮，并通过取消确保存量账号不被禁用。</p>
<p><b>前置条件</b>：超级管理员登录；platform1 为启用状态；严禁点击确认弹窗的「确定」。</p>
<p><b>测试步骤</b>：1) 进入平台管理员 Tab 2) 点击 platform1 行「禁用」3) 检查确认弹窗 4) 必须点击「取消」。</p>
<p><b>断言点</b>：alertdialog 标题和完整警告文案正确；取消/确定可见；取消后弹窗关闭，platform1 仍启用且禁用入口仍在。</p>
""")
def test_platform_admin_disable_confirmation_cancel(super_admin_page, base_url):
    page = super_admin_page

    with allure.step("步骤1：打开用户管理并进入平台管理员 Tab"):
        _goto_members(page, base_url)
        page.get_by_role("tab", name="平台管理员", exact=True).click()

    with allure.step("断言：platform1 行初始为启用且禁用入口可用"):
        row = _platform1_row(page)
        expect(row).to_be_visible(timeout=15000)
        expect(row.get_by_role("cell", name="platform1", exact=True)).to_be_visible()
        expect(row.get_by_role("cell", name="启用", exact=True)).to_be_visible()
        expect(row.get_by_role("button", name="禁用", exact=True)).to_be_enabled()

    with allure.step("步骤2：重新定位 platform1 行，点击禁用仅打开确认弹窗"):
        _platform1_row(page).get_by_role("button", name="禁用", exact=True).click()

    alert = page.get_by_role("alertdialog", name="确认禁用平台管理员？", exact=True)
    with allure.step("断言：禁用确认标题、目标账号和无法登录警告完整"):
        expect(alert).to_be_visible(timeout=10000)
        expect(alert.get_by_role("heading", name="确认禁用平台管理员？", exact=True)).to_be_visible()
        expect(alert).to_contain_text("将禁用平台管理员")
        expect(alert.get_by_text("「平台管理员1（platform1）」", exact=True)).to_be_visible()
        expect(alert).to_contain_text("。禁用后该账号无法登录。")

    with allure.step("断言：确认弹窗提供取消和确定，但后续只允许取消"):
        expect(alert.get_by_role("button", name="取消", exact=True)).to_be_visible()
        expect(alert.get_by_role("button", name="确定", exact=True)).to_be_visible()

    with allure.step("步骤3：点击取消，严禁点击确定"):
        alert.get_by_role("button", name="取消", exact=True).click()

    with allure.step("断言：确认弹窗关闭且 platform1 仍为启用，未发生禁用"):
        expect(alert).to_have_count(0)
        expect(page).to_have_url(MEMBERS_URL)
        row = _platform1_row(page)
        expect(row.get_by_role("cell", name="启用", exact=True)).to_be_visible()
        expect(row.get_by_role("button", name="禁用", exact=True)).to_be_visible()
        expect(row.get_by_role("button", name="启用", exact=True)).to_have_count(0)

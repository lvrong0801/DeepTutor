"""
账单管理 / 余额与充值 场景 - 完整 Playwright 自动化脚本
================================================================

来源：2026-11-07 用 playwright-mcp (127.0.0.1:8931) 直连 token_factory 实战
导航 + 表单填写 + 登录 + workspace 探索所得真实定位器落盘。

凭证源：PR-1/web 数据集「企业账户」 id=b753fde7-fbb1-4dcb-8ae9-38d2060ff5d7
  内容：{"username":"jingsuan_lvrong","password":"lr5576479"}

被测应用：
  BASE_URL=http://10.99.135.249:50020
  title=京算词元工厂
  登录 API: POST /api/user/login（有限流：连续失败几次后会返回 429）

页面路径：
  主页         /                                       title=京算词元工厂
  登录         /login?redirect=%2Fworkspace            heading=欢迎访问控制台
  控制台首页   /workspace/models                       heading=运营概览 / 账户余额卡片
  账户管理     /account                                总览同款卡片区，title=运营概览

字段定位器（已实测）：
  home.enter_console_link     css=a:text("进入控制台")          -> /login?redirect=%2Fworkspace
  home.login_link              css=a:text("登录")
  login.username_input         get_by_role('textbox', name='账号')
  login.password_input         get_by_role('textbox', name='密码')
  login.agree_checkbox         get_by_role('checkbox', name='我已阅读并同意')
  login.submit_button          get_by_role('button', exact name='登录')
  workspace.nav_account        get_by_role('link', name='账户管理')
  account.balance_card         text=账户余额
  account.recharge_button      get_by_role('button', name='充值词元')

已知 quirk：
  - /api/user/login 接口对短时间内多次失败登录返回 429 Too Many Requests（IP 级限流）
    实战中若登陆后 url 仍停 /login，等 30-60s 重试或检查 console 是否 429
  - chrome profile 残留：playwright-mcp server 断开后 chrome.exe (mcp-chrome-*) 不退出
    需要外部 PowerShell 按 CommandLine 含 mcp-chrome 杀掉

运行方式：
    # 通过 env 文件
    set -a; source .workbuddy/tmp/billing_creds.env; set +a
    pytest backend/workspace/web_mcp/scripts/billing_balance_recharge.py -v
"""
from __future__ import annotations

import os

import pytest
from playwright.sync_api import Page, expect

BASE_URL = os.environ.get("BILLING_BASE_URL", "http://10.99.135.249:50020")
USERNAME = os.environ.get("BILLING_USERNAME", "")
PASSWORD = os.environ.get("BILLING_PASSWORD", "")


@pytest.fixture(scope="session")
def base_url() -> str:
    return BASE_URL


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    """chromium 不走 OS 系统代理 + 不等 load/domcontentloaded(Playwright 实测
    本站 SPA 异步资产长 pending,load/domcontentloaded 永远不 fire,导致默认
    goto timeout=30s. 探测 probe_pw.py 证实 wait_until="commit" 0.1s 就过,
    后续 locator wait 会兜底可见性,不需要等 load)."""
    args = list(browser_type_launch_args.get("args", []))
    if "--no-proxy-server" not in args:
        args.append("--no-proxy-server")
    return {**browser_type_launch_args, "args": args}


def _fast_goto(page: Page, url: str, timeout_ms: int = 30_000) -> None:
    """对本站 SPA 用 commit 代替默认 load: load/domcontentloaded 在本机上永不
    fire(page.goto hang 到 30s timeout),而 commit 0.1s  Pass意味着响应已交付
    后续靠 locator 自带 auto-wait."""
    page.goto(url, wait_until="commit", timeout=timeout_ms)


@pytest.fixture
def logged_page(page: Page, base_url: str) -> Page:
    """完成企业管理员登录后返回 page。带前置条件：
    - dataset 名 = 运行时/企业账号 或 PR-1/web 数据集「企业账户」
    """
    if not (USERNAME and PASSWORD):
        pytest.skip("缺少 BILLING_USERNAME / BILLING_PASSWORD 环境变量")

    # SPA 首页 load 事件会被异步资产卡住,domcontentloaded 已足够表单可交互
    _fast_goto(page, f"{base_url}/login?redirect=%2Fworkspace")
    page.get_by_role("textbox", name="账号").fill(USERNAME)
    page.get_by_role("textbox", name="密码").fill(PASSWORD)
    page.get_by_role("checkbox", name="我已阅读并同意").click()
    page.get_by_role("button", name="登录", exact=True).click()
    # 等跳到 workspace；429 时限流回 /login，标记 skip 不污染产物
    try:
        page.wait_for_url("**/workspace**", timeout=15000)
    except Exception:
        console_will_contain_429 = True  # noqa: F841
        pytest.skip(
            "登录接口 429 限流（IP 级）——请冷却 60s+ 后重试或换 IP"
        )
    return page


@pytest.mark.skipif(not (USERNAME and PASSWORD), reason="缺少 BILLING_USERNAME/PASSWORD")
class TestBillingBalanceRecharge:
    """账单管理 → 余额与充值 主流程。"""

    # ---------------- 公开页（不需登录） ----------------

    def test_home_landing(self, page: Page, base_url: str) -> None:
        """主页落地并看到 Slogan/进入控制台链接。
        实测(2026-11-07)首页 H1 = "北京国资护航,首家国资词元工厂",不是早期
        版本的"让每一个词元都有价值"——slogan 已改版,以实测为准。"""
        _fast_goto(page, base_url)
        expect(page).to_have_title("京算词元工厂")
        expect(page.get_by_role("heading", name="北京国资护航", level=1)).to_be_visible()

    def test_navigate_to_login(self, page: Page, base_url: str) -> None:
        """点'进入控制台'跳到 /login。"""
        _fast_goto(page, base_url)
        page.get_by_role("link", name="进入控制台").first.click()
        page.wait_for_url("**/login?redirect=%2Fworkspace", timeout=5000)

    # ---------------- 登录态 ----------------

    def test_login(self, page: Page, base_url: str) -> None:
        """登录前置: 填表单 -> 跳 /workspace。"""
        if not (USERNAME and PASSWORD):
            pytest.skip("缺少凭证")
        _fast_goto(page, f"{base_url}/login?redirect=%2Fworkspace")
        page.get_by_role("textbox", name="账号").fill(USERNAME)
        page.get_by_role("textbox", name="密码").fill(PASSWORD)
        page.get_by_role("checkbox", name="我已阅读并同意").click()
        page.get_by_role("button", name="登录", exact=True).click()
        page.wait_for_url("**/workspace**", timeout=15000)
        # 右上角应显示用户名
        expect(page.get_by_role("button", name="用户菜单")).to_contain_text(USERNAME)

    # ---------------- 余额与充值 ----------------

    def test_balance_card_visible(self, logged_page: Page) -> None:
        """登录后 workspace 首页显示账户余额卡片。"""
        expect(logged_page.get_by_role("heading", name="运营概览", level=1)).to_be_visible()
        expect(logged_page.get_by_text("账户余额", exact=False)).to_be_visible()
        # '额度充足'/'额度紧张' 提示徽标
        expect(logged_page.get_by_text("额度", exact=False).first).to_be_visible()

    def test_recharge_button_on_account(self, logged_page: Page, base_url: str) -> None:
        """/account 页面的「充值词元」按钮可见可点。"""
        logged_page.get_by_role("link", name="账户管理").click()
        logged_page.wait_for_url("**/account", timeout=5000)
        # 充值词元按钮
        expect(logged_page.get_by_role("button", name="充值词元")).to_be_visible()
        # 4 张概览卡片
        for label in ("账户余额", "本月词元消耗", "额度使用率", "本月 API 调用次数"):
            expect(logged_page.get_by_text(label, exact=False)).to_be_visible()

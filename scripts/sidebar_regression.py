"""侧栏回归:① 测试用例分组可折叠;② 技能库/MCP 服务菜单项已移除。"""
import asyncio
import os
import sys

from playwright.async_api import async_playwright

CHROME = os.path.expandvars(
    r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe"
)
BASE = "http://127.0.0.1:3782"


async def main() -> int:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(
            executable_path=CHROME, headless=True,
            proxy={"server": "per-context"},
        )
        page = await browser.new_page()
        # 直接进项目内的测试用例页(顺便验证 owner 自动展开逻辑)
        await page.goto(f"{BASE}/testlab/projects/PR-0001/test-cases",
                        wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(4000)
        body = await page.inner_text("body")

        # ② 技能库 / MCP 服务不应再出现在测试平台侧栏
        # (页面正文里可能因基座其他 UI 含这些词,只查侧栏 nav 区)
        nav = page.locator('nav[aria-label="测试平台导航"]')
        nav_text = await nav.inner_text() if await nav.count() else ""
        print("侧栏包含「技能库」:", "技能库" in nav_text)
        print("侧栏包含「MCP 服务」:", "MCP 服务" in nav_text)
        print("侧栏包含「测试用例」:", "测试用例" in nav_text)

        # ① 折叠测试用例分组:默认(在 test-cases 页)应展开,点箭头后应收起
        toggle = nav.locator('button[aria-label*="测试用例"]')
        if not await toggle.count():
            print("[FAIL] 找不到测试用例折叠按钮")
            await browser.close()
            return 1
        before = await toggle.get_attribute("aria-expanded")
        nav_text_before = await nav.inner_text()
        initially_visible = "用例设计" in nav_text_before
        # 第一次点击:应收起
        await toggle.click()
        await page.wait_for_timeout(600)
        mid = await toggle.get_attribute("aria-expanded")
        nav_text_mid = await nav.inner_text()
        sub_hidden = "用例设计" not in nav_text_mid
        # 第二次点击:应重新展开
        await toggle.click()
        await page.wait_for_timeout(600)
        after = await toggle.get_attribute("aria-expanded")
        nav_text_after = await nav.inner_text()
        sub_visible = "用例设计" in nav_text_after
        print(f"初始 {before}(子项可见: {initially_visible}) -> 收起 {mid}(子项隐藏: {sub_hidden}) -> 展开 {after}(子项可见: {sub_visible})")

        ok = (
            "技能库" not in nav_text
            and "MCP 服务" not in nav_text
            and before == "true" and initially_visible
            and mid == "false" and sub_hidden
            and after == "true" and sub_visible
        )
        print("RESULT:", "PASS" if ok else "FAIL")
        await browser.close()
        return 0 if ok else 1


sys.exit(asyncio.run(main()))

"""复现平台自身流程(提取测试点)的报错提示样式。"""
import asyncio
import os
import sys

from playwright.async_api import async_playwright

CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
BASE = "http://127.0.0.1:3782"
OUT = r"D:\A-lvrong\PythonProject\DeepTutor\scripts"


async def main() -> int:
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, headless=True,
                                           proxy={"server": "per-context"})
        page = await browser.new_page()
        await page.goto(f"{BASE}/testlab/projects/PR-0001/test-cases/design",
                        wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(5000)

        # 填测试目标
        box = page.locator("textarea").first
        await box.fill("为登录功能设计测试用例")
        # 点「开始提取测试点」按钮
        btn = page.get_by_role("button", name="开始提取测试点")
        if not await btn.count():
            # 可能文案不同,列出所有按钮
            btns = await page.locator("button").all_inner_texts()
            print("buttons:", [b for b in btns if b.strip()][:30])
        else:
            await btn.first.click()
            await page.wait_for_timeout(6000)
            await page.screenshot(path=os.path.join(OUT, "extract_click.png"))
            # 收集 toast/错误提示
            toasts = await page.locator("[data-sonner-toast], [role=alert], [role=status]").all_inner_texts()
            print("toasts:", toasts[:10])
            body = await page.inner_text("body")
            for kw in ("HTTP error", "Error", "失败", "出错"):
                idx = body.find(kw)
                if idx >= 0:
                    print(f"正文含「{kw}」: {body[max(0, idx-100):idx+200]!r}")
                    break
        await browser.close()
        return 0


sys.exit(asyncio.run(main()))

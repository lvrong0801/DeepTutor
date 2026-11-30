"""复现:用例设计页 AI 助手报错 + 全站报错样式。"""
import asyncio
import os
import sys

from playwright.async_api import async_playwright

CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
BASE = "http://127.0.0.1:3782"
OUT = r"D:\A-lvrong\PythonProject\DeepTutor\scripts"


async def main() -> int:
    console_msgs: list[str] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, headless=True,
                                           proxy={"server": "per-context"})
        page = await browser.new_page()
        page.on("console", lambda m: console_msgs.append(f"[{m.type}] {m.text[:220]}"))
        page.on("pageerror", lambda e: console_msgs.append(f"[pageerror] {str(e)[:220]}"))

        await page.goto(f"{BASE}/testlab/projects/PR-0001/test-cases/design",
                        wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(6000)
        await page.screenshot(path=os.path.join(OUT, "design_page.png"), full_page=False)

        # 在聊天框输入一条消息并发送,观察报错
        box = page.locator("textarea").first
        if await box.count():
            await box.fill("帮我设计登录功能的测试用例")
            send = page.get_by_role("button").filter(has_not=page.locator("[data-slot]"))
            # 直接回车发送
            await box.press("Enter")
            await page.wait_for_timeout(8000)
            await page.screenshot(path=os.path.join(OUT, "design_after_send.png"))
        body = await page.inner_text("body")
        for kw in ("出错", "Error", "error", "连接", "ISSUE", "Issue"):
            if kw in body:
                idx = body.find(kw)
                print(f"正文含「{kw}」: ...{body[max(0, idx-80):idx+160]!r}...")
                break
        print("---console(前 25 条)---")
        for m in console_msgs[:25]:
            print(" ", m)
        await browser.close()
        return 0


sys.exit(asyncio.run(main()))

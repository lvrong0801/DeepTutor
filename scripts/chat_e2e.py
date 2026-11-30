"""端到端验证:用例设计页 AI 助手对话(经 :2026)。"""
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

        # AI 助手聊天输入框(右侧面板,placeholder 含「输入您的信息」)
        chat_box = page.locator('textarea[placeholder*="输入您的消息"]').first
        if not await chat_box.count():
            phs = await page.locator("textarea").evaluate_all(
                "els => els.map(e => e.placeholder)")
            print("textareas:", phs)
            await browser.close()
            return 1
        await chat_box.fill("你好,请用一句话介绍你能做什么")
        await chat_box.press("Enter")
        await page.wait_for_timeout(60000)
        await page.screenshot(path=os.path.join(OUT, "chat_e2e.png"))
        body = await page.inner_text("body")
        # 判断是否出现回复或报错
        has_error = ("无法连接 AI 服务" in body) or ("本次执行出错" in body)
        print("出现报错横幅:", has_error)
        for kw in ("无法连接 AI 服务", "本次执行出错", "响应超时"):
            if kw in body:
                i = body.find(kw)
                print("错误内容:", repr(body[max(0, i - 50):i + 200]))
                break
        await browser.close()
        return 0


sys.exit(asyncio.run(main()))

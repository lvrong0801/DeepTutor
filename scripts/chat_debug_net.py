"""调试:抓取 AI 面板请求失败的网络详情。"""
import asyncio, os, sys
from playwright.async_api import async_playwright

CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
BASE = "http://127.0.0.1:3782"

async def main():
    fails, console_msgs = [], []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, headless=True, proxy={"server": "per-context"})
        page = await browser.new_page()
        page.on("requestfailed", lambda r: fails.append(f"{r.method} {r.url} :: {r.failure}"))
        page.on("response", lambda r: fails.append(f"[resp {r.status}] {r.method} {r.url}") if r.status >= 400 else None)
        page.on("console", lambda m: console_msgs.append(f"[{m.type}] {m.text[:300]}"))
        await page.goto(f"{BASE}/testlab/projects/PR-0001/test-cases/design", wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(6000)
        box = page.locator('textarea[placeholder*="输入您的消息"]').first
        if not await box.count():
            print("no chat box"); await browser.close(); return
        await box.fill("你好")
        await box.press("Enter")
        await page.wait_for_timeout(15000)
        print("--- failed/4xx ---")
        for f in fails[:20]: print(" ", f)
        print("--- console ---")
        for c in console_msgs[:15]: print(" ", c)
        # 读取面板里实际用的 deploymentUrl
        cfg = await page.evaluate("() => localStorage.getItem('deep-agent-config')")
        print("localStorage deep-agent-config:", cfg)
        await browser.close()

sys.exit(asyncio.run(main()))

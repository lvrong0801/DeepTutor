"""复现 v7:只盯点击后的 4xx/5xx/FAIL 请求 URL。"""
import asyncio, os, sys, time
from playwright.async_api import async_playwright

CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
BASE = "http://127.0.0.1:3782"

async def main():
    events = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, headless=True, proxy={"server": "per-context"})
        page = await browser.new_page(viewport={"width": 1600, "height": 900})
        page.on("response", lambda r: events.append((time.time(), r.status, r.request.method, r.url)) if r.status >= 400 else None)
        page.on("requestfailed", lambda r: events.append((time.time(), "FAIL", r.request.method, r.url + " :: " + str(r.failure))))
        await page.goto(f"{BASE}/testlab/projects", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(9000)
        events.clear()
        await page.locator('button[role="tab"]', has_text="资料").first.click()
        await page.wait_for_timeout(3000)
        events.clear()  # 清掉货架 tab 自身的加载
        await page.evaluate("""() => {
            const a = [...document.querySelectorAll('a')].find(x => x.textContent.includes('知识中心'));
            a.click();
        }""")
        await page.wait_for_timeout(9000)
        print("url:", page.url)
        for t, s, m, u in events:
            print(f"  [{s}] {m} {u[:160]}")
        if not events:
            print("  (无 4xx/FAIL)")
        await browser.close()

asyncio.run(main())

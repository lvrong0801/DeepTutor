"""复现 v3:抓点击资料行时的全部请求与响应码。"""
import asyncio, os, sys
from playwright.async_api import async_playwright

CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
BASE = "http://127.0.0.1:3782"

async def main():
    reqs = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, headless=True, proxy={"server": "per-context"})
        page = await browser.new_page(viewport={"width": 1600, "height": 900})
        page.on("response", lambda r: reqs.append(f"[{r.status}] {r.request.method} {r.url[:140]}"))
        page.on("requestfailed", lambda r: reqs.append(f"[FAIL] {r.request.method} {r.url[:140]} :: {r.failure}"))
        await page.goto(f"{BASE}/testlab/projects", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(8000)
        reqs.clear()
        ziliao = page.locator('button[role="tab"]', has_text="资料").first
        await ziliao.click(); await page.wait_for_timeout(1500)
        link = page.locator('a:has-text("知识中心")').first
        await link.click()
        await page.wait_for_timeout(9000)
        print("url:", page.url)
        print("--- requests since click ---")
        for r in reqs: print(" ", r)
        await browser.close()

asyncio.run(main())

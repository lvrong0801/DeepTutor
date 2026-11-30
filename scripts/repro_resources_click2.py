"""复现 v2:展开侧栏,进资料货架,点击各功能,跟踪 URL。"""
import asyncio, os, sys
from playwright.async_api import async_playwright

CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
BASE = "http://127.0.0.1:3782"

async def main():
    msgs = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, headless=True, proxy={"server": "per-context"})
        page = await browser.new_page(viewport={"width": 1600, "height": 900})
        page.on("console", lambda m: msgs.append(f"[{m.type}] {m.text[:200]}"))
        page.on("pageerror", lambda e: msgs.append(f"[pageerror] {str(e)[:300]}"))
        await page.goto(f"{BASE}/testlab/projects", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(8000)

        # 展开侧栏:找 aria-label 含 展开或 expand 的按钮
        expand = page.locator('button[aria-label*="展开"], button[aria-label*="expand" i], button[title*="展开"]').first
        if await expand.count():
            await expand.click()
            await page.wait_for_timeout(1200)
        print("tabs now:", await page.locator('button[role="tab"]').all_inner_texts())

        ziliao = page.locator('button[role="tab"]', has_text="资料").first
        if not await ziliao.count():
            ziliao = page.locator('button[role="tab"][aria-label*="资料"], button[role="tab"][aria-label*="Resources" i]').first
        print("ziliao found:", await ziliao.count())
        if await ziliao.count():
            await ziliao.click()
            await page.wait_for_timeout(2000)
            print("after 资料:", page.url)
            rows = [t.strip() for t in await page.locator("a").all_inner_texts() if t.strip()]
            print("links:", rows[:20])
            for label in ["聊天历史", "收藏夹", "知识中心"]:
                link = page.locator(f'a:has-text("{label}")').first
                if await link.count():
                    await link.click()
                    await page.wait_for_timeout(6000)
                    print(f"after {label}: url={page.url}")
                else:
                    print(f"missing: {label}")
        print("--- console tail ---")
        for c in msgs[-12:]: print(" ", c)
        await page.screenshot(path="scripts/shot_resources.png")
        await browser.close()

asyncio.run(main())

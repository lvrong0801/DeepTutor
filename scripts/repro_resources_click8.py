"""复现 v8:系统性对照 - 面板内/面板外链接,真实点击,监控全部请求。"""
import asyncio, os, sys, time
from playwright.async_api import async_playwright

CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
BASE = "http://127.0.0.1:3782"

async def main():
    reqs, errs = [], []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, headless=True, proxy={"server": "per-context"})
        page = await browser.new_page(viewport={"width": 1600, "height": 900})
        page.on("request", lambda r: reqs.append(f"{r.method} {r.url[:120]}") if "_next/static" not in r.url and "_next/chunks" not in r.url else None)
        page.on("pageerror", lambda e: errs.append(str(e)[:300]))
        await page.goto(f"{BASE}/testlab/projects", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(9000)

        # A. 面板外:主页货架的 全部项目 行
        home_tab = page.locator('button[role="tab"]', has_text="主页").first
        if not await home_tab.count():
            home_tab = page.locator('button[role="tab"]').first
        await home_tab.click(); await page.wait_for_timeout(2500)
        reqs.clear()
        link = page.locator('a:has-text("新对话")').first
        if await link.count():
            await link.click(); await page.wait_for_timeout(6000)
        print("A(主页货架-新对话):", page.url)
        print("  reqs:", reqs[-6:])

        # B. 回 testlab,进资料,等 5 秒再点
        await page.goto(f"{BASE}/testlab/projects", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(8000)
        await page.locator('button[role="tab"]', has_text="资料").first.click()
        await page.wait_for_timeout(5000)
        reqs.clear()
        await page.evaluate("""() => {
            const a = [...document.querySelectorAll('a')].find(x => x.textContent.includes('聊天历史'));
            a.click();
        }""")
        await page.wait_for_timeout(8000)
        print("B(资料货架-聊天历史,合成):", page.url)
        print("  reqs:", reqs[-8:])
        print("  pageerrors:", errs[-4:])
        await browser.close()

asyncio.run(main())

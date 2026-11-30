"""复现:主页侧栏「资料」货架各功能点击后浏览器去哪了。"""
import asyncio, os, sys
from playwright.async_api import async_playwright

CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
BASE = "http://127.0.0.1:3782"

async def main():
    console_msgs, nav_fails = [], []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, headless=True, proxy={"server": "per-context"})
        page = await browser.new_page()
        page.on("console", lambda m: console_msgs.append(f"[{m.type}] {m.text[:200]}"))
        page.on("pageerror", lambda e: console_msgs.append(f"[pageerror] {str(e)[:300]}"))
        page.on("requestfailed", lambda r: nav_fails.append(f"{r.method} {r.url} :: {r.failure}"))
        page.on("response", lambda r: nav_fails.append(f"[{r.status}] {r.url}") if r.status >= 400 else None)

        await page.goto(f"{BASE}/testlab/projects", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(8000)
        print("start url:", page.url)

        # 找到「资料」货架 tab
        tab = page.locator('button[role="tab"]', has_text="资料").first
        if not await tab.count():
            # fallback: 任意 role=tab 列出文本
            texts = await page.locator('button[role="tab"]').all_inner_texts()
            print("tabs:", texts)
        else:
            await tab.click()
            await page.wait_for_timeout(1500)
            print("after 资料 click:", page.url)

        rows = await page.locator("a.dt-navigation-row").all_inner_texts()
        print("资源行:", [t.strip() for t in rows if t.strip()][:12])

        for label in ["聊天历史", "知识中心"]:
            link = page.locator(f'a.dt-navigation-row:has-text("{label}")').first
            if not await link.count():
                print(f"no link: {label}"); continue
            await link.click()
            await page.wait_for_timeout(6000)
            print(f"after {label}: url={page.url}")

        print("--- console ---")
        for c in console_msgs[-15:]: print(" ", c)
        print("--- net ---")
        for f in nav_fails[-10:]: print(" ", f)
        await browser.close()

sys.exit(asyncio.run(main()))

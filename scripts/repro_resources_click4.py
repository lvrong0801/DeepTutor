"""复现 v4:对比同一侧栏不同行的 href 与点击结果。"""
import asyncio, os, sys
from playwright.async_api import async_playwright

CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
BASE = "http://127.0.0.1:3782"

async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, headless=True, proxy={"server": "per-context"})
        page = await browser.new_page(viewport={"width": 1600, "height": 900})
        await page.goto(f"{BASE}/testlab/projects", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(8000)
        ziliao = page.locator('button[role="tab"]', has_text="资料").first
        await ziliao.click(); await page.wait_for_timeout(2000)

        # 知识中心 anchor 的外层结构
        info = await page.evaluate("""() => {
            const span = [...document.querySelectorAll('a')].find(a => a.textContent.trim() === '知识中心');
            if (!span) return 'NOT FOUND';
            const chain = [];
            let el = span;
            for (let i = 0; i < 6 && el; i++) {
                chain.push(`${el.tagName}.${(el.className||'').toString().slice(0,80)}`);
                el = el.parentElement;
            }
            const rect = span.getBoundingClientRect();
            const topEl = document.elementFromPoint(rect.x + rect.width/2, rect.y + rect.height/2);
            return {chain, rect: {x: rect.x, y: rect.y, w: rect.width, h: rect.height},
                    topAtPoint: topEl ? `${topEl.tagName}.${(topEl.className||'').toString().slice(0,80)}` : 'null',
                    href: span.getAttribute('href')};
        }""")
        print("知识中心:", info)

        # 对比:顶部 OverviewRow 全部资料
        info2 = await page.evaluate("""() => {
            const a = [...document.querySelectorAll('a')].find(a => a.textContent.trim() === '全部资料');
            if (!a) return 'NOT FOUND';
            const rect = a.getBoundingClientRect();
            const topEl = document.elementFromPoint(rect.x + rect.width/2, rect.y + rect.height/2);
            return {href: a.getAttribute('href'), topAtPoint: topEl ? topEl.tagName : 'null'};
        }""")
        print("全部资料:", info2)

        # 分别点击并观察
        for label in ["全部资料", "知识中心"]:
            link = page.locator(f'a:has-text("{label}")').first
            await link.click()
            await page.wait_for_timeout(6000)
            print(f"after {label}: url={page.url}")
        await browser.close()

asyncio.run(main())

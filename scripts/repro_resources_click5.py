"""复现 v5:命中行的 elementFromPoint 与事件可达性。"""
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
        await page.locator('button[role="tab"]', has_text="资料").first.click()
        await page.wait_for_timeout(2500)

        info = await page.evaluate("""() => {
            const out = {};
            for (const label of ['知识中心', '全部资料', '全部项目']) {
                const a = [...document.querySelectorAll('a')].find(x => x.textContent.includes(label));
                if (!a) { out[label] = 'NOT FOUND'; continue; }
                const r = a.getBoundingClientRect();
                const el = document.elementFromPoint(r.x + r.width/2, r.y + Math.min(r.height/2, 12));
                out[label] = {
                    href: a.getAttribute('href'),
                    top: el ? el.tagName + '|' + (el.className||'').toString().slice(0,60) : 'null',
                    same: el === a || a.contains(el),
                    visible: r.width > 0 && r.height > 0,
                };
            }
            return out;
        }""")
        for k, v in info.items(): print(k, '=>', v)
        await browser.close()

asyncio.run(main())

"""复现 v6:合成 click 与真实 click 对照,并追踪 defaultPrevented。"""
import asyncio, os, sys
from playwright.async_api import async_playwright

CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
BASE = "http://127.0.0.1:3782"

async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, headless=True, proxy={"server": "per-context"})
        page = await browser.new_page(viewport={"width": 1600, "height": 900})
        page.on("console", lambda m: print("  console:", m.text[:180]) if m.type in ("error","warning") else None)
        await page.goto(f"{BASE}/testlab/projects", wait_until="domcontentloaded", timeout=90000)
        await page.wait_for_timeout(8000)
        await page.locator('button[role="tab"]', has_text="资料").first.click()
        await page.wait_for_timeout(2500)

        # 安装追踪:document 捕获阶段记录 click 目标与 preventDefault 状态
        await page.evaluate("""() => {
            window.__clicks = [];
            document.addEventListener('click', e => {
                const a = e.target.closest && e.target.closest('a');
                window.__clicks.push({tag: e.target.tagName, anchor: a ? a.getAttribute('href') : null,
                                      prevented: e.defaultPrevented, phase: e.eventPhase});
            }, true);
        }""")

        # 合成 click(直接在 anchor 上触发)
        await page.evaluate("""() => {
            const a = [...document.querySelectorAll('a')].find(x => x.textContent.includes('知识中心'));
            a.click();
        }""")
        await page.wait_for_timeout(8000)
        print("after synthetic click:", page.url)
        print("clicks:", await page.evaluate("window.__clicks"))

        if "/knowledge-bases" not in page.url:
            # 真实鼠标点击对照
            await page.mouse.click(24, 300)  # 随便一个位置先不纠结
            link = page.locator('a:has-text("知识中心")').first
            await link.click()
            await page.wait_for_timeout(8000)
            print("after real click:", page.url)
            print("clicks:", await page.evaluate("window.__clicks"))
        await browser.close()

asyncio.run(main())

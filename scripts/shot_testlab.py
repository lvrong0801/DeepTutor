import asyncio, os, sys
from playwright.async_api import async_playwright
CHROME = os.path.expandvars(r"%LOCALAPPDATA%\ms-playwright\chromium-1248\chrome-win64\chrome.exe")
async def main():
    async with async_playwright() as pw:
        b = await pw.chromium.launch(executable_path=CHROME, headless=True, proxy={"server": "per-context"})
        p = await b.new_page(viewport={"width": 1600, "height": 900})
        await p.goto("http://127.0.0.1:3782/testlab/projects", wait_until="domcontentloaded", timeout=90000)
        await p.wait_for_timeout(9000)
        await p.screenshot(path="scripts/shot_testlab.png")
        print("url:", p.url)
        await b.close()
asyncio.run(main())

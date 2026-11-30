"""Read-only acceptance of an actual DeepTutor frontend in its isolated Chrome."""
from __future__ import annotations

import asyncio
import json
import urllib.parse
from pathlib import Path

from deeptutor.testlab_backend.agents.web_mcp.shared_browser import (
    cdp_endpoint, run_browser_scope,
)


async def main() -> None:
    url = "http://127.0.0.1:3782/login?next=%2Ftestlab%2Fprojects"
    async with run_browser_scope({"web_execution_mode": "headful"}):
        from playwright.async_api import async_playwright

        driver = await async_playwright().start()
        page = None
        try:
            browser = await driver.chromium.connect_over_cdp(cdp_endpoint(), timeout=30_000)
            if not browser.contexts:
                raise RuntimeError("专用 Chrome 缺少默认持久上下文")
            page = await browser.contexts[0].new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            await page.wait_for_function(
                "document.body.innerText.includes('DeepTutor') && "
                "(document.querySelector('#password') || document.body.innerText.includes('项目'))",
                timeout=25_000,
            )
            result = {
                "url": page.url,
                "title": await page.title(),
                "input_count": await page.locator("input").count(),
                "login_form": await page.locator("#password").count() == 1,
                "body_marker": "DeepTutor" in await page.evaluate("document.body.innerText"),
                "body_excerpt": (await page.evaluate("document.body.innerText"))[:1600],
            }
            if result["login_form"]:
                # HTML required validation is a real user interaction, but sends no
                # credentials and cannot create, alter, or guess an account.
                await page.locator("button[type='submit']").click()
                result["required_username"] = await page.locator("#username").evaluate(
                    "(element) => element.validity.valueMissing",
                )
                result["required_password"] = await page.locator("#password").evaluate(
                    "(element) => element.validity.valueMissing",
                )
                assert result["required_username"] and result["required_password"], result
                assert urllib.parse.urlsplit(page.url).path == "/login", result
                # Deliberately invalid test credentials exercise the response
                # presentation only; this neither guesses nor resets an account.
                await page.locator("#username").fill("__login_connectivity_probe__")
                await page.locator("#password").fill("intentionally-invalid")
                await page.locator("button[type='submit']").click()
                message = page.locator("form p")
                await message.wait_for(state="visible", timeout=15_000)
                result["invalid_login_error"] = (await message.inner_text()).strip()
                assert result["invalid_login_error"] == "Incorrect username or password", result
                await page.screenshot(path=str(Path(__file__).resolve().parents[1] / "data" / "tmp" / "testlab-login-error-actual.png"))
            await page.screenshot(path=str(Path(__file__).resolve().parents[1] / "data" / "tmp" / "testlab-login-actual.png"))
            print("ACTUAL_FRONTEND", json.dumps(result, ensure_ascii=False), flush=True)
            assert result["body_marker"]
            assert result["login_form"] or "testlab/projects" in result["url"]
            result["business_page_verified"] = (
                not result["login_form"]
                and urllib.parse.urlsplit(page.url).path == "/testlab/projects"
            )
            if result["login_form"]:
                await page.goto(
                    "http://127.0.0.1:3782/testlab/projects",
                    wait_until="domcontentloaded", timeout=30_000,
                )
                actual = urllib.parse.urlsplit(page.url)
                result["protected_route"] = page.url
                assert actual.path == "/login", page.url
                assert urllib.parse.parse_qs(actual.query)["next"] == ["/testlab/projects"], page.url
                result["login_required_for_projects"] = True
            print("ACTUAL_FRONTEND_RESULT", json.dumps(result, ensure_ascii=False), flush=True)
        finally:
            if page is not None:
                await page.close()
            await driver.stop()


if __name__ == "__main__":
    asyncio.run(main())

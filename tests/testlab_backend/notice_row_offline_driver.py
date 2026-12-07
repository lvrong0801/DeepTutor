"""Isolated offline runner for the notice case's actual locator and row assertions."""
import importlib.util
import json
from pathlib import Path
import re
import sys
from types import ModuleType

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[2]
CASE = ROOT / "backend/workspace/webtest/tests/PR-1/WT-20261205-CBE8/test_case.py"
EVIDENCE = ROOT / "backend/workspace/webtest/allure-results/PR-1/WTR-20261207-1C5FD8"


def case_module():
    """Load the actual case helpers without importing real authentication fixtures."""
    session = ModuleType("offline_platform_admin_session")
    for name in (
        "open_platform_page", "platform_admin_context", "platform_admin_page",
        "platform_admin_state", "verify_platform_admin_role",
    ):
        setattr(session, name, None)
    sys.modules["utils.platform_admin_session"] = session
    spec = importlib.util.spec_from_file_location("offline_notice_case", CASE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def expect_assertion(action, message):
    try:
        action()
    except AssertionError as exc:
        assert message in str(exc), str(exc)
    else:
        raise AssertionError(message)


def minimal_fixture():
    fields = {
        "unique_id": "e5ff76ebca", "title": "WSF-QA-TC-008-e5ff76ebca-系统通知",
        "priority": "普通", "notice_type": "系统通知",
        "publish_display": "2026-12-07 00:00",
        "expire_display": "2026-12-14 00:00",
    }
    other = {
        **fields, "unique_id": "2a0edc8250",
        "title": "WSF-QA-TC-009-2a0edc8250-系统通知",
        "priority": "紧急",
    }

    def row(owner, *, suffix="", hidden=False, summary_title=False, marker=""):
        title = f'<p id="title">{owner["title"]}{suffix}</p>'
        if summary_title:
            # Text in a later summary segment must not select the whole row.
            title += f"<p>{fields['title']}</p>"
        attributes = ' hidden data-kind="hidden"' if hidden else ""
        if marker:
            attributes += f' data-kind="{marker}"'
        return (
            f"<tr{attributes}>"
            f"<td>{title}<span>截断展示的公告正文</span></td>"
            f"<td>{owner['priority']}</td>"
            f"<td>{owner['notice_type']}</td>"
            f"<td>{owner['publish_display']}</td>"
            f"<td>{owner['expire_display']}</td>"
            "<td>已发布</td>"
            "<td><button><span>查看</span></button><button>编辑</button></td>"
            "</tr>"
        )

    html = (
        "<main><table><thead>"
        f'<tr><th colspan="7">{fields["title"]}</th></tr></thead><tbody>'
        + row(fields, suffix="-别人的更长标题")
        + row(other)
        + row(fields, hidden=True)
        + row(other, summary_title=True)
        + row(fields)
        + "</tbody></table></main>"
    )
    return fields, html, lambda: row(fields, marker="duplicate")


def run():
    if len(sys.argv) < 2:
        raise ValueError("offline mode is required: minimal or an attachment filename")
    mode = sys.argv[1]
    duplicate_row = None
    if mode == "minimal":
        fields, html, duplicate_row = minimal_fixture()
    else:
        if Path(mode).name != mode or not mode.endswith(".html"):
            raise ValueError("only a single evidence HTML filename is allowed")
        fields = json.loads(sys.argv[2])
        html = (EVIDENCE / mode).read_text(encoding="utf-8")
    case = case_module()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome-for-testing", headless=True)
        try:
            context = browser.new_context(java_script_enabled=False, offline=True)
            page = context.new_page()
            page.route("**/*", lambda route: route.abort())
            page.set_content(html, wait_until="load")
            main = page.get_by_role("main").last
            page.set_default_timeout(5000)
            row = case._owned_notice_row(main, fields)
            print("MATCH", json.dumps({
                "count": row.count(), "rows": row.all_inner_texts(),
            }, ensure_ascii=False), flush=True)
            assert row.count() == 1
            # Use the actual production assertions, including visibility, all
            # seven fields, and the read-only detail button.
            case._verify_owned_notice_row(main, fields)
            assert row.evaluate("element => element.hidden") is False
            if mode == "minimal":
                hidden = main.locator('[data-kind="hidden"]')
                assert hidden.locator("td").count() == 7
                assert hidden.is_hidden()
                titles = main.locator(
                    "table tbody tr > td:first-child > p:first-child",
                ).get_by_text(fields["title"], exact=True)
                rows = titles.locator("xpath=ancestor::tr[1]")
                assert titles.count() == 2
                assert rows.count() == 2
                assert rows.filter(visible=True).count() == 1
                # Same title, different case identity: reject, not silently accept.
                expect_assertion(
                    lambda: case._owned_notice_row(main, {
                        **fields, "unique_id": "2a0edc8250",
                    }),
                    "唯一ID",
                )
                # A duplicate visible record must not be dismissed with first().
                page.set_content(
                    html.replace("</tbody>", duplicate_row() + "</tbody>"),
                    wait_until="load",
                )
                duplicate = main.locator('[data-kind="duplicate"]')
                assert duplicate.locator("td").count() == 7
                assert titles.count() == 3
                assert case._owned_notice_row(main, fields).count() == 2
                expect_assertion(
                    lambda: case._verify_owned_notice_row(main, fields),
                    "Actual value: 2",
                )
            else:
                # Capture the victim's count before any later DOM manipulation.
                old = main.locator("table tbody tr").filter(
                    has_text=fields["unique_id"],
                ).filter(
                    has=main.locator("td:first-child").filter(
                        has_text=re.compile(re.escape(fields["title"])),
                    ),
                )
                assert old.count() == 0
            print("isolated notice locator passed", flush=True)
            return 0
        finally:
            browser.close()


if __name__ == "__main__":
    raise SystemExit(run())

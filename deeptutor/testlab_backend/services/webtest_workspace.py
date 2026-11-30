"""
Web 自动化测试套件沉淀(workspace/webtest)

python+playwright+pytest+allure 四件套:

    workspace/webtest/
        conftest.py            # sync_playwright 浏览器夹具(base_url 走 WEBTEST_BASE_URL)
        pytest.ini             # pytest 基本配置
        tests/<项目编号>/<WT-XXX>/   # 每套件一目录,内含 test_*.py + conftest 注入
        allure-results/<项目编号>/<运行标识>/   # 每次执行独立 alluredir
        allure-reports/<项目编号>/<运行标识>/index.html

脚本由 web_agent 生成(save_web_test_script 落盘 + 双写 MinIO 成果物),
执行走 web_case_runner(pytest 子进程,cwd=_WEBTEST_ROOT)。
"""

import re
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_WEBTEST_ROOT = _PROJECT_ROOT / "backend" / "workspace" / "webtest"

_ROOT_CONFTEST = '''"""webtest 套件根 conftest:浏览器与 base_url 夹具(python+playwright+pytest+allure)"""

import os

import pytest
from playwright.sync_api import sync_playwright


class _HeadfulBrowser:
    """仅为有头且未显式设置视口的 context 跟随最大化窗口。"""

    def __init__(self, browser, *, headless: bool) -> None:
        self._browser = browser
        self._headless = headless

    def new_context(self, *args, **kwargs):
        if not self._headless and "viewport" not in kwargs and "no_viewport" not in kwargs:
            kwargs["no_viewport"] = True
        return self._browser.new_context(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._browser, name)


@pytest.fixture(scope="session")
def base_url() -> str:
    return os.environ.get("WEBTEST_BASE_URL", "")


@pytest.fixture(scope="session")
def _pw():
    with sync_playwright() as pw:
        yield pw


@pytest.fixture(scope="session")
def browser(_pw):
    headless = os.environ.get("WEBTEST_HEADLESS", "1") != "0"
    # 本机可见试跑使用 Google Chrome 与其独立 context；默认无人值守使用 Chromium。
    # 系统未安装 Chrome 时保留原有 Chromium 行为，不接管日常 Chrome 登录目录。
    channel = os.environ.get("WEBTEST_BROWSER_CHANNEL") or ("chrome" if not headless else None)
    launch_args = [] if headless else ["--start-maximized"]
    b = _pw.chromium.launch(headless=headless, channel=channel, args=launch_args)
    yield _HeadfulBrowser(b, headless=headless)
    b.close()


@pytest.fixture()
def page(browser, base_url):
    context = browser.new_context(base_url=base_url or None, ignore_https_errors=True)
    pg = context.new_page()
    yield pg
    context.close()
'''

_PYTEST_INI = """[pytest]
addopts = -q --tb=short
"""

_CASE_MSG_LIMIT = 2000


def webtest_root() -> Path:
    return _WEBTEST_ROOT


def ensure_scaffold() -> Path:
    """创建 webtest 根骨架(conftest/pytest.ini/tests/allure 目录),幂等。"""
    root = _WEBTEST_ROOT
    for sub in ("tests", "allure-results", "allure-reports"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    conftest = root / "conftest.py"
    if not conftest.exists():
        conftest.write_text(_ROOT_CONFTEST, encoding="utf-8")
    ini = root / "pytest.ini"
    if not ini.exists():
        ini.write_text(_PYTEST_INI, encoding="utf-8")
    return root


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", text).strip("_").lower()
    return slug or "case"


def suite_dir(project_identifier: str, wt_identifier: str) -> Path:
    return _WEBTEST_ROOT / "tests" / project_identifier / wt_identifier


def save_suite_script(
    project_identifier: str,
    wt_identifier: str,
    name: str,
    script_content: str,
) -> tuple[Path, str]:
    """把 python pytest 脚本落盘为套件,返回(绝对路径, 相对 webtest 根的路径)。

    同一套件重复保存视为"原地更新":先清掉旧 test_*.py 再写新文件,
    否则自愈迭代留下的 test_case_2/3/... 陈旧脚本会被 pytest 一并收集。
    """
    ensure_scaffold()
    sdir = suite_dir(project_identifier, wt_identifier)
    sdir.mkdir(parents=True, exist_ok=True)

    filename = f"test_{_slug(name)}.py"
    if not filename.startswith("test"):
        filename = f"test_{filename}"
    target = sdir / filename
    for stale in sdir.glob("test_*.py"):
        if stale != target:
            stale.unlink()
    target.write_text(script_content, encoding="utf-8")

    rel = target.relative_to(_WEBTEST_ROOT).as_posix()
    return target, rel


def resolve_script(rel_or_abs: str) -> Path | None:
    """把 script_path(webtest 相对路径或绝对路径)解析为安全绝对路径。"""
    p = Path(rel_or_abs)
    candidate = p if p.is_absolute() else _WEBTEST_ROOT / p
    try:
        candidate = candidate.resolve()
        candidate.relative_to(_WEBTEST_ROOT.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None

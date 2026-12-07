"""公告定位器离线回归：使用独立解释器读取合成 DOM 与历史快照。"""
import json
import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[2]
DRIVER = ROOT / "tests/testlab_backend/notice_row_offline_driver.py"
PYTHON = ROOT / ".venv/Scripts/python.exe"
TEMP = ROOT / ".workbuddy/test-temp/notice-row-offline"
TEMP.mkdir(parents=True, exist_ok=True)
HISTORICAL_RESULT = ROOT / "backend/workspace/webtest/allure-results/PR-1/WTR-20261207-1C5FD8"


def _run(*arguments):
    env = dict(
        os.environ, PYTHONDONTWRITEBYTECODE="1",
        TEMP=str(TEMP), TMP=str(TEMP), TMPDIR=str(TEMP),
    )
    return subprocess.run(
        [str(PYTHON), "-B", str(DRIVER), *arguments],
        cwd=ROOT, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=120, check=False,
    )


def test_exact_first_cell_title_and_identity_guard():
    """独立执行生产定位及行校验；不解释宿主 pytest 计数差异的根因。"""
    result = _run("minimal")
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "filename,unique_id,title,priority,notice_type",
    [
        (
            "21b41805-52a4-4746-bc09-5453d75197cf-attachment.html",
            "e5ff76ebca",
            "WSF-QA-WSF-1025-TC-008-e5ff76ebca-系统通知-普通-已发布",
            "普通", "系统通知",
        ),
        (
            "03b756de-1e34-412b-a956-6f475e8c80c9-attachment.html",
            "2a0edc8250",
            "WSF-QA-WSF-1025-TC-009-2a0edc8250-系统告警-紧急-已发布",
            "紧急", "系统告警",
        ),
    ],
)
def test_original_failure_dom_and_fields(
    filename, unique_id, title, priority, notice_type,
):
    if not (HISTORICAL_RESULT / filename).is_file():
        pytest.skip("历史原件未随工程交付保留；最小 DOM 回归仍为稳定覆盖")
    result = _run(filename, json.dumps({
        "unique_id": unique_id, "title": title,
        "priority": priority, "notice_type": notice_type,
        "publish_display": "2026-12-07 00:00",
        "expire_display": "2026-12-14 00:00",
    }, ensure_ascii=False))
    assert result.returncode == 0, result.stdout + result.stderr

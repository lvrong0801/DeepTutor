import pytest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from deeptutor.testlab_backend.services import allure_report


def _report_tree(tmp_path, monkeypatch):
    root = tmp_path / "webtest"
    results = root / "allure-results" / "PR-1" / "WTR-1"
    monkeypatch.setattr(allure_report, "_ROOTS", {"webtest": root})
    results.mkdir(parents=True)
    (results / "1-result.json").write_text("{}", encoding="utf-8")
    output = root / "allure-reports" / "PR-1" / "WTR-1"
    output.mkdir(parents=True)
    junit = output / "junit.xml"
    junit.write_text("<testsuite tests='1'/>", encoding="utf-8")
    return root, output, junit


def _fake_run(cmd, **_kwargs):
    output = Path(cmd[cmd.index("-o") + 1])
    assert "--clean" in cmd
    for stale in output.iterdir():
        stale.unlink()
    (output / "index.html").write_text("new report", encoding="utf-8")
    return SimpleNamespace(returncode=0, stderr=b"")


def test_allure_clean_output_does_not_delete_run_junit(tmp_path, monkeypatch):
    root, output, junit = _report_tree(tmp_path, monkeypatch)
    (output / "index.html").write_text("old report", encoding="utf-8")
    with patch.object(allure_report, "_ROOTS", {"webtest": root}), patch.object(
        allure_report, "allure_cli_available", return_value=True,
    ), patch.object(allure_report.subprocess, "run", side_effect=_fake_run) as run:
        report = allure_report.generate_single_file_report("PR-1", "WTR-1", "webtest")

    assert report == "allure-reports/PR-1/WTR-1/index.html"
    assert junit.read_text(encoding="utf-8") == "<testsuite tests='1'/>"
    assert (output / "index.html").read_text(encoding="utf-8") == "new report"
    output_arg = Path(run.call_args.args[0][run.call_args.args[0].index("-o") + 1])
    assert output_arg != output
    assert not output_arg.exists(), "已完成/失败的临时报告目录必须回收"


def test_report_failure_retains_previous_html_and_run_junit(tmp_path, monkeypatch):
    root, output, junit = _report_tree(tmp_path, monkeypatch)
    old_report = output / "index.html"
    old_report.write_text("previous report", encoding="utf-8")
    with patch.object(allure_report, "_ROOTS", {"webtest": root}), patch.object(
        allure_report, "allure_cli_available", return_value=True,
    ), patch.object(allure_report.subprocess, "run", return_value=SimpleNamespace(
        returncode=1, stderr=b"generation failed",
    )):
        assert allure_report.generate_single_file_report("PR-1", "WTR-1", "webtest") is None

    assert old_report.read_text(encoding="utf-8") == "previous report"
    assert junit.is_file()
    assert list(output.parent.iterdir()) == [output]


@pytest.mark.skipif(not allure_report.allure_cli_available(), reason="需要本机 Allure/Java")
def test_real_allure_clean_leaves_complete_junit_downloadable(tmp_path, monkeypatch):
    root, output, junit = _report_tree(tmp_path, monkeypatch)
    xml = b'<testsuite tests="1" failures="0" errors="0" skipped="0"/>'
    junit.write_bytes(xml)
    with patch.object(allure_report, "_ROOTS", {"webtest": root}):
        report = allure_report.generate_single_file_report("PR-1", "WTR-1", "webtest")

    assert report is not None, "本机已有 Allure/Java，真实报告生成不可跳过"
    assert (output / "index.html").stat().st_size > 0
    assert junit.read_bytes() == xml
    assert list(output.parent.iterdir()) == [output]

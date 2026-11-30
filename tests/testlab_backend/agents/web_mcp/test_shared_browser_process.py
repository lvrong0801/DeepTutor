"""Managed Chrome identity must not depend on Windows' console locale."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from deeptutor.testlab_backend.agents.web_mcp import shared_browser
from scripts import testlab_stack as stack


def completed_process(stdout: bytes, returncode: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=b"")


def windows_process_payload() -> bytes:
    return json.dumps({
        "ProcessId": 31208,
        "ExecutablePath": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "CommandLine": "chrome.exe --user-data-dir=D:\\平台\\chrome-profile",
        "CreatedAtMs": 1795050143437,
    }, ensure_ascii=False).encode("utf-8")


def test_windows_process_query_isolates_non_utf8_console_diagnostics(monkeypatch, capsys):
    payload = windows_process_payload()
    observed = {}

    def run(command, **kwargs):
        observed["command"] = command
        observed.update(kwargs)
        # The PowerShell payload is always explicitly UTF-8. This wrapper
        # simulates a localized launcher warning emitted before that payload.
        return completed_process("中文警告\r\n".encode("gbk") + payload + b"\r\n")

    monkeypatch.setattr(shared_browser.os, "name", "nt")
    with patch.object(subprocess, "run", side_effect=run):
        result = shared_browser.browser_process_facts(31208)

    assert result == {
        "pid": 31208,
        "executable_path": r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "command_line": "chrome.exe --user-data-dir=D:\\平台\\chrome-profile",
        "created_at": 1795050143.437,
    }
    assert "text" not in observed
    assert observed["command"][-3:] == ["-NonInteractive", "-Command", "-"]
    script = observed["input"].decode("utf-8")
    assert "[Console]::OutputEncoding = $OutputEncoding" in script
    assert "$args" not in script
    assert "ProcessId=31208" in script
    assert "CreatedAtMs" in script
    assert not capsys.readouterr().err


@pytest.mark.parametrize("stdout", [b"", b"\xff\xce\xd8\xfe\xed"])
def test_invalid_console_output_fails_closed(stdout):
    with patch.object(shared_browser.os, "name", "nt"), patch.object(
        subprocess, "run", return_value=completed_process(stdout),
    ):
        query = shared_browser._process_query(31208)
    assert query.facts is None
    assert query.error == ("invalid_query_output" if stdout else None)


@pytest.mark.skipif(sys.platform != "win32", reason="real Windows PowerShell transport")
def test_live_powershell_process_query_preserves_script_arguments():
    facts = shared_browser.browser_process_facts(os.getpid())
    assert facts is not None
    assert facts["pid"] == os.getpid()
    assert facts["executable_path"]
    assert facts["created_at"] > 0


def test_process_match_rejects_pid_mismatch_and_child_processes():
    if shared_browser.os.name == "nt":
        profile = r"D:\平台\chrome-profile"
        owner = {"executable_path": r"C:\Program Files\Google\Chrome\Application\chrome.exe"}
        command = rf'chrome.exe --type=gpu-process --user-data-dir="{profile}" --remote-debugging-port=9222'
    else:
        profile = "/tmp/platform/chrome-profile"
        owner = {"executable_path": "/opt/google/chrome/chrome"}
        command = f"chrome --type=gpu-process --user-data-dir={profile} --remote-debugging-port=9222"
    facts = {
        "pid": 123, "executable_path": owner["executable_path"],
        "command_line": command, "created_at": 1795050143.437,
    }
    owner["created_at"] = facts["created_at"]
    with patch.object(shared_browser, "profile_dir", return_value=shared_browser.Path(profile)), patch.object(
        shared_browser, "browser_process_facts", return_value=facts,
    ):
        assert shared_browser.browser_process_matches(31208, owner=owner) is False
        facts["pid"] = 31208
        assert shared_browser.browser_process_matches(31208, owner=owner) is False


def test_chrome_readiness_does_not_break_full_stack_start(monkeypatch):
    """A successful Chrome check must not hit a missing full_stack variable."""
    from scripts import testlab_stack as stack

    service = stack.Service("backend_8200", "test", 8200, "/health")
    monkeypatch.delenv("TESTLAB_SUPERVISED_WORKER", raising=False)
    monkeypatch.setattr(stack, "start_shared_chrome", lambda: None)
    monkeypatch.setattr(stack, "ensure_testlab_dependencies", lambda services: None)
    monkeypatch.setattr(stack, "ensure_mcps", lambda: True)
    monkeypatch.setattr(stack, "health_ok", lambda service, timeout=3: True)
    with patch.object(stack, "selected_services", return_value=([service], {service.key})):
        result = stack.cmd_start(Namespace(
            action="start", only=None, mcp=True, web_mode="start", foreground=False,
        ))
    assert result == 0


def test_registration_recovery_requires_exact_launch_evidence(monkeypatch, tmp_path):
    from scripts import testlab_stack as stack

    executable = str(shared_browser.Path(tmp_path / "Chrome" / "chrome.exe"))
    profile = str(tmp_path / "browser prof" / "chrome-profile")
    command = [executable, "--remote-debugging-port=9222", f"--user-data-dir={profile}"]
    service = stack.Service(
        "shared_chrome", "test", 9222, "/json/version", command=command,
        log_path=tmp_path / "browser.log",
    )
    service.log_file.parent.mkdir(parents=True, exist_ok=True)
    service.log_file.write_text(
        "===== 2026-11-19 09:02:23 start: "
        + subprocess.list2cmdline(command)
        + " =====\n[spawn] shared_chrome: breakaway OK pid=31208\n"
        + 'DevTools listening on ws://127.0.0.1:9222/devtools/browser/id\n',
        encoding="utf-8",
    )
    import datetime as dt
    import re
    created = dt.datetime(2026, 11, 19, 9, 2, 23).timestamp()
    query = shared_browser.ProcessQuery(facts={"created_at": created})
    monkeypatch.setattr(stack, "browser_root", lambda: tmp_path / "browser")
    (tmp_path / "browser").mkdir(exist_ok=True)
    launch_id = "legacy-registration-test"
    (tmp_path / "browser" / "chrome-launches.jsonl").write_text(json.dumps({
        "launch_id": launch_id, "phase": "spawned", "pid": 31208,
        "created_at": created, "executable_path": executable,
    }) + "\n", encoding="utf-8")
    monkeypatch.setattr(stack, "shared_browser_process_query", lambda pid: query)
    monkeypatch.setattr(stack, "shared_browser_facts", lambda pid: dict(query.facts))
    monkeypatch.setattr(stack, "pid_alive", lambda _pid: True)
    monkeypatch.setattr(stack, "IS_WINDOWS", True)
    monkeypatch.setattr(stack, "probe_cdp", lambda: {"browser": "Chrome/test"})
    with (
        patch.object(stack, "RUN_DIR", tmp_path / "pids"),
        patch.object(stack, "read_pid_record", return_value={
            "pid": 31208, "cmd": command, "created_at": created, "launch_id": launch_id,
        }),
        patch.object(stack, "write_browser_owner") as write_owner,
        patch.object(stack, "managed_browser_identity", return_value={
            "pid": 31208, "created_at": created, "launch_id": launch_id,
        }),
        patch.object(stack, "browser_process_matches", return_value=True),
    ):
        matches = list(re.finditer(
            r"===== (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) start: (\S.*) =====\r?\n"
            r"\[spawn\] shared_chrome: breakaway OK pid=(\d+)(?=\r?\n)",
            service.log_file.read_text(encoding="utf-8"),
        ))
        assert len(matches) == 1
        assert stack._recover_spawned_chrome(service) is True
        write_owner.assert_called_once_with(31208, facts=query.facts, launch_id=launch_id)
        monkeypatch.setattr(stack, "shared_browser_process_query", lambda pid: SimpleNamespace(
            error=None, facts={"created_at": created + 30},
        ))
        assert stack._recover_spawned_chrome(service) is False


def test_chrome_selector_preserves_service_and_rejects_rust_viewer(monkeypatch, tmp_path):
    from scripts import testlab_stack as stack

    executable = tmp_path / "rustup.exe"
    executable.touch()
    monkeypatch.setenv("TESTLAB_CHROME_EXECUTABLE", str(executable))
    with pytest.raises(RuntimeError, match="不是 Chrome"):
        stack.find_test_chrome()
    monkeypatch.delenv("TESTLAB_CHROME_EXECUTABLE")
    monkeypatch.setattr(stack, "find_test_chrome", lambda: executable)
    monkeypatch.setattr(stack, "shared_chrome_service", lambda path: stack.Service(
        "shared_chrome", "test Chrome", 9222, "/json/version", command=[str(path)],
    ))

    monkeypatch.chdir(tmp_path)
    services, keys = stack.selected_services(Namespace(
        action="start", only="shared_chrome", web_mode="start", mcp=False,
    ))
    assert keys == {"shared_chrome"}
    assert [service.key for service in services] == ["shared_chrome"]


def test_unregistered_healthy_cdp_is_never_adopted(monkeypatch):
    from scripts import testlab_stack as stack

    service = stack.Service("shared_chrome", "test Chrome", 9222, "/json/version")
    monkeypatch.setattr(stack, "find_test_chrome", lambda: shared_browser.Path("chrome.exe"))
    monkeypatch.setattr(stack, "shared_chrome_service", lambda executable: service)
    monkeypatch.setattr(stack, "health_ok", lambda service, timeout=3: True)
    monkeypatch.setattr(stack, "port_in_use", lambda port: True)
    with (
        patch.object(stack, "managed_browser_identity", return_value=None),
        patch.object(stack, "read_pid_record", return_value={"pid": 31208}),
        patch.object(stack, "clear_pid") as clear_record,
        patch.object(stack, "spawn", side_effect=AssertionError("must not open another Chrome")),
        patch.object(stack, "write_browser_owner", side_effect=AssertionError("must not adopt a CDP process")),
        patch.object(stack, "_recover_spawned_chrome", return_value=False),
    ):
        with pytest.raises(RuntimeError, match="未核验进程"):
            stack.ensure_shared_chrome_cli()
    clear_record.assert_not_called()

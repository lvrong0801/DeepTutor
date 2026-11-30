import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from scripts import bsk_daemon


def test_control_records_stay_in_project_not_private_daemon_home(tmp_path, monkeypatch):
    records = tmp_path / "control"
    monkeypatch.setattr(bsk_daemon, "CONTROL_DIR", records)
    monkeypatch.setattr(bsk_daemon, "LOG_FILE", records / "daemon.log")
    monkeypatch.setattr(bsk_daemon, "PID_FILE", records / "daemon.pid")

    daemon_home = bsk_daemon.BSK_HOME
    bsk_daemon._ensure_control_dir()

    assert records.is_dir()
    assert daemon_home == bsk_daemon.BSK_HOME
    assert bsk_daemon.LOG_FILE.parent == bsk_daemon.PID_FILE.parent == records
    assert not daemon_home.joinpath("daemon.log").exists()


def test_status_capture_contains_json_list_for_existing_backend(monkeypatch, capfd):
    monkeypatch.setattr(bsk_daemon, "_bsk_status", lambda: {"pid": 42, "browsers": [{"instance_id": "chrome"}]})
    assert bsk_daemon.cmd_status(SimpleNamespace(json=False)) == 0
    outputs = capfd.readouterr().out.strip().splitlines()
    assert json.loads(outputs[-1])["browsers"][0]["instance_id"] == "chrome"


def test_ipc_permission_failure_is_visible_in_captured_status(monkeypatch, capfd):
    monkeypatch.setattr(bsk_daemon, "_bsk_status", lambda: {"status_error": {"returncode": 2, "message": "pipe access denied"}})
    assert bsk_daemon.cmd_status(SimpleNamespace(json=False)) == 2
    outputs = capfd.readouterr().out.strip().splitlines()
    assert "pipe access denied" in outputs[0]
    assert json.loads(outputs[-1])["status_error"]["message"] == "pipe access denied"


def test_permission_denied_detached_start_guides_to_external_terminal(tmp_path, monkeypatch, capfd):
    records = tmp_path / "control"
    records.mkdir()
    daemon_log = records / "daemon.log"
    daemon_log.write_text("rolling file appender failed: PermissionDenied", encoding="utf-8")
    monkeypatch.setattr(bsk_daemon, "BSK_EXE", Path(__file__))
    monkeypatch.setattr(bsk_daemon, "CONTROL_DIR", records)
    monkeypatch.setattr(bsk_daemon, "LOG_FILE", daemon_log)
    monkeypatch.setattr(bsk_daemon, "PID_FILE", records / "daemon.pid")
    monkeypatch.setattr(bsk_daemon, "_daemon_reachable", lambda: False)
    monkeypatch.setattr(bsk_daemon, "_bsk_status", lambda timeout=5: {})
    process = SimpleNamespace(pid=9876, returncode=101, poll=lambda: 101)
    real_popen = bsk_daemon.subprocess.Popen

    def fake_popen(command, *args, **kwargs):
        if str(command[0]) == str(bsk_daemon.BSK_EXE):
            flags = kwargs["creationflags"]
            assert flags & bsk_daemon.DETACHED_PROCESS
            assert flags & bsk_daemon.CREATE_NEW_PROCESS_GROUP
            assert flags & bsk_daemon.CREATE_BREAKAWAY_FROM_JOB
            assert not flags & bsk_daemon.CREATE_NO_WINDOW
            return process
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(bsk_daemon.subprocess, "Popen", fake_popen)

    assert bsk_daemon.cmd_start(SimpleNamespace()) == 3
    assert "PowerShell" in capfd.readouterr().out


def test_production_control_does_not_use_private_home_for_its_output():
    project = Path(bsk_daemon.__file__).resolve().parent.parent
    expected = project / "data" / "browser-skill-control"
    assert bsk_daemon.CONTROL_DIR == expected
    assert bsk_daemon.LOG_FILE.parent == expected
    assert bsk_daemon.PID_FILE.parent == expected


def test_capture_rejects_external_paths_and_mutating_commands(tmp_path, monkeypatch):
    root = tmp_path / "control" / "queries"
    root.mkdir(parents=True)
    monkeypatch.setattr(bsk_daemon, "QUERY_DIR", root)
    with pytest.raises(ValueError, match="只能位于"):
        bsk_daemon._capture_destination(str(tmp_path / "outside.json"))
    with pytest.raises(ValueError, match="只能位于"):
        bsk_daemon._capture_destination(str(tmp_path / "control" / "nested" / "outside.json"))
    with pytest.raises(RuntimeError, match="只允许只读 status"):
        bsk_daemon.main(["--result-file", str(root / "new.json"), "start"])
    assert json.loads((root / "new.json").read_text(encoding="utf-8"))["returncode"] == 1


def test_controller_has_no_desktop_ipc_or_browser_command_relay():
    """Shell execution would not grant daemon pipe access, so do not advertise it."""
    assert not hasattr(bsk_daemon, "_run_windows_shell_capture")
    assert not hasattr(bsk_daemon, "_run_windows_shell_browser_command")
    assert "browser-command" not in bsk_daemon.build_parser().format_help()


@pytest.mark.parametrize("arguments", [
    ("status",),
    ("navigate", "https://example.test/health", "--session", "own-session"),
    ("cooperate", "sync", "--session", "own-session", "--policy", "target"),
    ("evaluate", "({checked:true})", "--session", "own-session",
     "--context", "context-1", "--observation", "observation-1"),
    ("session", "start", "--browser", "dedicated-chrome", "--agent-name", "DeepTutorProbe"),
    ("session", "stop", "own-session"),
])
def test_browser_protocol_whitelist_accepts_only_modelled_calls(arguments):
    from deeptutor.testlab_backend.services.web_browser_suite import validate_bsk_arguments

    assert validate_bsk_arguments(arguments) == arguments


@pytest.mark.parametrize("arguments", [
    (),
    ("daemon", "start"),
    ("daemon", "stop"),
    ("session", "stop", "--browser", "owned", "--all"),
    ("session", "stop"),
    ("session", "start", "--browser", "dedicated", "--incognito"),
    ("tab", "borrow", "872", "--session", "owned"),
    ("navigate", "file:///tmp/test.html", "--session", "owned"),
    ("navigate", "https://example.test", "--session"),
    ("status", "--json"),
    ("status", "--unknown", "value"),
    ("evaluate", "location.href", "--session", "owned"),
    ("cooperate", "sync", "--session", "owned", "--policy", "auto"),
])
def test_browser_protocol_whitelist_fails_closed(arguments):
    from deeptutor.testlab_backend.services.web_browser_suite import (
        BrowserSuiteError, validate_bsk_arguments,
    )

    with pytest.raises(BrowserSuiteError):
        validate_bsk_arguments(arguments)


def test_direct_browser_protocol_is_bounded_and_disables_auto_start(monkeypatch):
    from deeptutor.testlab_backend.services import web_browser_suite

    checked = []
    monkeypatch.setattr(web_browser_suite, "_direct_bsk_command", lambda arguments, environment: (
        checked.append((arguments, environment)) or
        SimpleNamespace(returncode=0, stdout='{"browsers": []}', stderr="")
    ))
    assert web_browser_suite.run_bsk_sync(("status",)) == {"browsers": []}
    assert checked[0][0] == ("status",)
    assert checked[0][1]["BSK_AUTO_START"] == "0"


def test_ordinary_shell_relay_is_not_an_ipc_permission_bypass():
    from deeptutor.testlab_backend.services import web_browser_suite

    assert web_browser_suite._ipc_access_denied(SimpleNamespace(
        returncode=2, stdout="IPC named pipe: access denied (os error 5)", stderr="",
    ))
    assert not web_browser_suite._ipc_access_denied(SimpleNamespace(
        returncode=1, stdout="protocol mismatch", stderr="",
    ))
    assert not hasattr(bsk_daemon, "_run_windows_shell_browser_command")


def test_browser_status_permission_error_is_not_a_browser_substitution():
    import importlib.util
    from unittest.mock import patch
    import types

    with patch.dict("sys.modules", {"deeptutor.testlab_backend.api.deps": types.SimpleNamespace(CurrentUserIdDep=int)}):
        spec = importlib.util.spec_from_file_location(
            "isolated_bsk_daemon_api",
            Path(__file__).resolve().parents[2] / "deeptutor" / "testlab_backend" / "api" / "v2" / "bsk_daemon.py",
        )
        api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(api)
    assert not hasattr(api, "_windows_shell_status")

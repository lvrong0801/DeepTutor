import os
from pathlib import Path
import pytest
import shutil
import sys

from deeptutor.runtime import source_python as bootstrap

from deeptutor.runtime.source_python import (
    configure_source_runtime,
    source_python,
    source_python_command,
)


def test_windows_uses_base_python_and_keeps_venv_packages(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    project = tmp_path / "project"
    venv = project / ".venv"
    base = tmp_path / "base"
    venv.mkdir(parents=True)
    base.mkdir()
    (base / "python.exe").write_bytes(b"executable fixture")
    (venv / "pyvenv.cfg").write_text(f"home = {base}\n", encoding="utf-8")

    interpreter, dependencies = source_python(project)

    assert interpreter == base / "python.exe"
    assert dependencies == [venv / "Lib" / "site-packages"]
    env = {"PYTHONPATH": "C:/existing", "PATH": "C:/host-tools"}
    env["SYSTEMROOT"] = r"D:\Windows"
    configure_source_runtime(env, project)
    assert env["PATH"] == os.pathsep.join([
        str(base), "C:/host-tools", r"D:\Windows\System32",
        r"D:\Windows\System32\WindowsPowerShell\v1.0",
    ])
    assert env["PYTHONPATH"].split(os.pathsep) == [
        str(project), str(venv / "Lib" / "site-packages"), "C:/existing",
    ]
    assert env["DEEPTUTOR_SOURCE_ROOT"] == str(project)
    assert source_python_command(project, ["-m", "uvicorn", "app:api"]) == [
        str(base / "python.exe"), "-m", "deeptutor.runtime.source_python",
        "-m", "uvicorn", "app:api",
    ]


@pytest.mark.parametrize("inherited_path", [None, "", "   "])
def test_visible_mcp_without_path_still_has_builtin_windows_tools(
    tmp_path, monkeypatch, inherited_path,
):
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setenv("SYSTEMROOT", r"D:\Windows")
    monkeypatch.delenv("USERPROFILE", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.setattr(bootstrap.shutil, "which", lambda *_args, **_kwargs: None)
    env = {} if inherited_path is None else {"PATH": inherited_path}

    configure_source_runtime(env, tmp_path)

    assert env["PATH"].split(os.pathsep) == [
        str(Path(sys.executable).parent), r"D:\Windows\System32",
        r"D:\Windows\System32\WindowsPowerShell\v1.0",
    ]


def test_minimal_windows_ipc_runtime_finds_existing_bsk_in_documented_user_directory(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(os, "name", "nt")
    profile = tmp_path / "profile"
    cli = profile / ".local" / "bin" / "bsk.exe"
    cli.parent.mkdir(parents=True)
    cli.write_bytes(b"isolated CLI fixture")
    values = {"SYSTEMROOT": r"D:\Windows", "USERPROFILE": str(profile), "PATH": r"C:\existing-tools"}
    monkeypatch.setattr(os, "environ", values)
    monkeypatch.setattr(bootstrap.shutil, "which", lambda name, path=None: (
        str(cli) if name == "bsk.exe" else None
    ))
    env = {"PYTHONIOENCODING": "utf-8"}

    configure_source_runtime(env, tmp_path)

    assert env["USERPROFILE"] == str(profile)
    assert env["PATH"].split(os.pathsep) == [
        str(Path(sys.executable).parent), str(cli.parent),
        r"D:\Windows\System32", r"D:\Windows\System32\WindowsPowerShell\v1.0",
    ]
    assert env["PATH"].split(os.pathsep)[0] != r"C:\existing-tools"


def test_windows_system_directories_are_not_duplicated_case_insensitively(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setenv("SYSTEMROOT", r"D:\Windows")
    monkeypatch.delenv("USERPROFILE", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("HOME", raising=False)
    system32 = r"D:\Windows\System32"
    powershell = r"D:\Windows\System32\WindowsPowerShell\v1.0"
    monkeypatch.setattr(bootstrap.shutil, "which", lambda *_args, **_kwargs: None)
    env = {"PATH": os.pathsep.join([r"d:\windows\system32", powershell])}

    configure_source_runtime(env, tmp_path)


    assert env["PATH"].split(os.pathsep) == [
        str(Path(sys.executable).parent), r"d:\windows\system32", powershell,
    ]


def test_minimal_windows_ipc_runtime_preserves_existing_profile_locations(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(os, "name", "nt")
    values = {
        "SYSTEMROOT": r"D:\Windows", "USERPROFILE": r"D:\Users\test",
        "APPDATA": r"D:\Users\test\AppData\Roaming",
        "LOCALAPPDATA": r"D:\Users\test\AppData\Local",
    }
    monkeypatch.setattr(os, "environ", values)
    env = {"PYTHONIOENCODING": "utf-8"}

    configure_source_runtime(env, tmp_path)

    assert env["SystemRoot"] == r"D:\Windows"
    assert env["USERPROFILE"] == values["USERPROFILE"]
    assert env["HOME"] == values["USERPROFILE"]
    assert env["APPDATA"] == values["APPDATA"]
    assert env["LOCALAPPDATA"] == values["LOCALAPPDATA"]
    assert "KIMI_K3_API_KEY" not in env


def test_explicit_windows_ipc_directories_are_never_replaced(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    env = {
        "USERPROFILE": r"D:\Existing\Profile", "HOME": r"D:\Existing\CustomHome",
        "APPDATA": r"D:\Existing\Roaming", "LOCALAPPDATA": r"D:\Existing\Local",
        "SYSTEMROOT": r"D:\Windows",
    }
    before = dict(env)

    configure_source_runtime(env, tmp_path)

    assert {key: env[key] for key in before if key != "PATH"} == before


def test_missing_venv_falls_back_to_current_interpreter(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    interpreter, dependencies = source_python(tmp_path)
    assert interpreter == Path(__import__("sys").executable)
    assert dependencies == []


def test_script_bootstrap_initializes_pth_and_preserves_script_import_path(tmp_path, monkeypatch):
    project = tmp_path / "project"
    script = project / "scripts" / "worker.py"
    script.parent.mkdir(parents=True)
    script.write_text("from worker_support import value\n", encoding="utf-8")
    packages = project / ".venv" / "Lib" / "site-packages"
    monkeypatch.setenv("DEEPTUTOR_SOURCE_ROOT", str(project))
    monkeypatch.setattr(bootstrap, "source_python", lambda _root: (Path("python.exe"), [packages]))
    monkeypatch.setattr(sys, "argv", ["source_python", str(script), "2027"])
    calls = []
    monkeypatch.setattr(bootstrap.site, "addsitedir", lambda path: calls.append(("site", path)))
    monkeypatch.setattr(
        bootstrap.runpy, "run_path", lambda path, run_name: calls.append((path, run_name)),
    )

    bootstrap.main()

    assert calls == [("site", str(packages)), (str(script), "__main__")]
    assert sys.path[0] == str(script.parent)
    assert sys.argv == [str(script), "2027"]


@pytest.mark.skipif(os.name != "nt", reason="real Windows system tool lookup")
def test_minimal_mcp_runtime_resolves_powershell_and_preserves_python_precedence(
    tmp_path,
):
    env = {"PYTHONIOENCODING": "utf-8"}

    configure_source_runtime(env, tmp_path)

    assert env["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).parent)
    assert shutil.which("powershell", path=env["PATH"]) is not None


@pytest.mark.skipif(os.name != "nt", reason="documented Windows command")
def test_documented_command_enters_source_runtime_without_global_activation():
    from scripts import testlab_stack as stack

    env = dict(os.environ)
    env.pop("DEEPTUTOR_TESTLAB_RUNTIME_READY", None)
    result = __import__("subprocess").run([
        sys.executable, str(Path(stack.__file__).resolve()),
        "browser-login", "--browser", "invalid",
    ], cwd=Path(stack.__file__).resolve().parent.parent, env=env,
       capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 1
    assert "ModuleNotFoundError" not in result.stderr
    assert "--browser" not in result.stdout


@pytest.mark.skipif(os.name != "nt", reason="real Shell launch with isolated profile")
def test_shell_process_matches_exact_isolated_profile_and_reports_exit(tmp_path):
    from scripts import testlab_stack as stack
    from deeptutor.runtime.windows_native_process import WindowsShellProcess
    from deeptutor.testlab_backend.agents.web_mcp.shared_browser import _process_query

    executable = stack.find_test_chrome()
    if executable is None:
        pytest.skip("no installed test Chrome")
    profile = tmp_path / "isolated-profile"
    profile.mkdir()
    port = 9670
    command = [
        str(executable), f"--remote-debugging-port={port}",
        f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
    ]
    proc = WindowsShellProcess(command, tmp_path)
    try:
        query = _process_query(proc.pid)
        assert query.error is None, f"Windows identity query incomplete: {query.error}"
        assert query.facts is not None, f"Shell Chrome exited immediately: {proc.poll()}"
        facts = query.facts
        assert Path(facts["executable_path"]).resolve() == executable.resolve()
        assert str(profile) in facts["command_line"]
        assert proc.poll() is None
    finally:
        if proc.poll() is None:
            __import__("subprocess").run([
                "taskkill", "/PID", str(proc.pid), "/T", "/F",
            ], capture_output=True, check=False)
        proc.close()
    facts = _process_query(proc.pid).facts
    assert facts is None, "only the exact test child must be terminated"

import os
from pathlib import Path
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
    env = {"PYTHONPATH": "C:/existing"}
    configure_source_runtime(env, project)
    assert env["PYTHONPATH"].split(os.pathsep) == [
        str(project), str(venv / "Lib" / "site-packages"), "C:/existing",
    ]
    assert env["DEEPTUTOR_SOURCE_ROOT"] == str(project)
    assert source_python_command(project, ["-m", "uvicorn", "app:api"]) == [
        str(base / "python.exe"), "-m", "deeptutor.runtime.source_python",
        "-m", "uvicorn", "app:api",
    ]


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

"""Interpreter selection for source-launched local services.

On this Windows host the uv venv trampoline starts with a low-integrity token.
The token prevents BrowserSkill IPC. Bypass the trampoline, not the venv's
packages: the base interpreter keeps the host token while preserving the same
third-party dependency directory and its normal ``.pth`` initialization.
"""
from __future__ import annotations

import os
from pathlib import Path
import runpy
import site
import sys


def source_python(project_root: Path) -> tuple[Path, list[Path]]:
    """Return the source service interpreter and its dependency directories."""
    venv = project_root / ".venv"
    if os.name != "nt":
        candidate = venv / "bin" / "python"
        return (candidate if candidate.is_file() else Path(sys.executable), [])

    candidate = venv / "Scripts" / "python.exe"
    config = venv / "pyvenv.cfg"
    if config.is_file():
        for line in config.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            if separator and key.strip().lower() == "home":
                home = Path(value.strip())
                base = home / "python.exe"
                if base.is_file():
                    return base, [venv / "Lib" / "site-packages"]
    return (candidate if candidate.is_file() else Path(sys.executable), [])


def configure_source_runtime(env: dict[str, str], project_root: Path) -> None:
    """Preserve the project root, venv packages, and caller's PYTHONPATH."""
    _, dependency_dirs = source_python(project_root)
    paths = [str(project_root), *(str(path) for path in dependency_dirs)]
    inherited = env.get("PYTHONPATH", "").strip()
    if inherited:
        paths.append(inherited)
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["DEEPTUTOR_SOURCE_ROOT"] = str(project_root)


def source_python_command(project_root: Path, arguments: list[str]) -> list[str]:
    """Run a module or script after normal venv site initialization.

    Merely putting site-packages on PYTHONPATH does not execute pywin32.pth.
    The module bootstrap uses ``site.addsitedir`` before delegating to runpy.
    """
    python, dependency_dirs = source_python(project_root)
    if not dependency_dirs:
        return [str(python), *arguments]
    return [str(python), "-m", "deeptutor.runtime.source_python", *arguments]


def main() -> None:
    """Initialize the existing venv site, then run the requested entry point."""
    root = Path(os.environ.get("DEEPTUTOR_SOURCE_ROOT") or Path.cwd())
    _, dependency_dirs = source_python(root)
    for directory in dependency_dirs:
        site.addsitedir(str(directory))
    arguments = sys.argv[1:]
    if not arguments:
        raise SystemExit("usage: python -m deeptutor.runtime.source_python (-m module | script) ...")
    if arguments[0] == "-m":
        if len(arguments) < 2:
            raise SystemExit("-m requires a module name")
        sys.argv = arguments[1:]
        runpy.run_module(arguments[1], run_name="__main__", alter_sys=True)
        return
    script = Path(arguments[0]).resolve()
    sys.path.insert(0, str(script.parent))
    sys.argv = [str(script), *arguments[1:]]
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()

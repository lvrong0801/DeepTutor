"""Run the existing source production builder inside the project interpreter.

The TestLab launcher can be invoked by a bare system Python. Importing the
full application launcher there would require optional terminal/runtime
packages before it can even execute ``npm``. This intentionally narrow entry
point lives in the project's existing virtual environment instead.
"""
from __future__ import annotations

from pathlib import Path


def main(
    source: str,
    npm: str,
    api_base: str,
    auth_enabled: str,
    dist_dir: str | None = None,
) -> int:
    if auth_enabled.strip().casefold() not in {"true", "false"}:
        print("生产前端构建失败: AUTH 必须是 true 或 false", flush=True)
        return 2
    from deeptutor.runtime.launcher import _ensure_source_production_build

    try:
        _ensure_source_production_build(
            Path(source).resolve(),
            npm,
            api_base=api_base,
            auth_enabled=auth_enabled.strip().casefold() == "true",
            dist_dir=dist_dir,
        )
    except (OSError, RuntimeError, SystemExit) as exc:
        print(f"生产前端构建失败: {exc}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    import sys

    if len(sys.argv) not in {4, 5, 6}:
        raise SystemExit("usage: production_build.py SOURCE NPM API_BASE AUTH [DIST_DIR]")
    raise SystemExit(main(*sys.argv[1:]))
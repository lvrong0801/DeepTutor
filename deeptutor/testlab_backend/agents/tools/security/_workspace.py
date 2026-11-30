"""Confinement for optional paths supplied to the original security tools."""
from pathlib import Path


def safe_workspace_path(value: str | Path, *, root: Path) -> Path:
    """Keep absolute and relative resolved children inside the declared root.

    Tool output names may contain a project subdirectory but must never replace
    SECURITY_WORKSPACE or traverse out of it. No directory or file is created.
    """
    if not str(value).strip():
        raise ValueError("安全测试输出路径不能为空")
    base = root.resolve()
    supplied = Path(value)
    resolved = (supplied if supplied.is_absolute() else base / supplied).resolve()
    if resolved == base or not resolved.is_relative_to(base):
        raise ValueError("安全测试输出必须位于 SECURITY_WORKSPACE 内")
    return resolved

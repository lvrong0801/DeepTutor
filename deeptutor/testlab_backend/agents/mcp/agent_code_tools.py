"""Per-agent project-code access, with no shell or arbitrary filesystem writes.

Scopes are repository-relative and can also be addressed by a root-local short
path. No DSH runtime code is executed, edited, or imported by this module.
"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

_REPO = Path(__file__).resolve().parents[4]
_AGENTS = "deeptutor/testlab_backend/agents"
_SERVICES = "deeptutor/testlab_backend/services"
_API = "deeptutor/testlab_backend/api/v2"
_MAX_BYTES = 512 * 1024

# These source ownership boundaries are fixed by trusted backend configuration,
# not supplied by a model. Cross-agent infrastructure is not implicitly writable.
_OWNERSHIP = {
    "web_agent": ("web_mcp", "web", "webtest", ("web",), ("web_functions",)),
    "api_agent": ("api", "api", "api", ("api_",), ("api_tests", "api_management")),
    "perf_agent": ("perf", "perf", "perftest", ("perf_",), ("perf_tests",)),
    "perf_llm_agent": ("perf_llm", "perf_llm", "perftest_llm", ("perf_",), ("perf_tests",)),
    "perf_business_agent": ("perf_business", "perf_business", "perftest_business", ("perf_",), ("perf_tests",)),
    "security_agent": ("security", "security", "security", ("pentest_",), ("security_tests",)),
    "android_agent": ("android", "android", "android", ("android_", "midscene_"), ("android_tests",)),
    "testcase_generator_agent": ("testcase", "testcase", "testcase", ("testcase_", "test_case_"), ("testcases",)),
    "scheduler_agent": ("scheduler", "scheduler", "scheduler", ("scheduler_", "task_scheduler", "schedule_validation"), ()),
    "infra_agent": ("infra", "infra", "infra", ("infra_",), ()),
    "chat_agent": ("chat", "chat", "chat", (), ()),
}
_SUFFIXES = frozenset({".py", ".js", ".mjs", ".ts", ".tsx", ".json", ".yaml", ".yml", ".toml"})
_BLOCKED_NAMES = frozenset({"creds.py", "credentials.json", "secrets.json", "secrets.yaml", "secrets.yml"})


def _agent_slug() -> str:
    slug = os.environ.get("TESTLAB_AGENT_SLUG", "").strip()
    if os.environ.get("TESTLAB_ENABLE_CODE_EDIT") != "1" or slug not in _OWNERSHIP:
        raise ValueError("当前进程未获项目代码编辑授权")
    return slug


def code_scope(agent_slug: str, root: Path | None = None) -> tuple[Path, ...]:
    group, tool_group, workspace, service_prefixes, api_prefixes = _OWNERSHIP[agent_slug]
    base = (root or _REPO).resolve()
    paths = [
        base / _AGENTS / group,
        base / _AGENTS / "tools" / tool_group,
        base / "backend" / "workspace" / workspace,
        base / "tests" / "testlab_backend" / "agents" / group,
        *[
            (base / _SERVICES / name)
            for name in _existing_names(base / _SERVICES)
            if name.startswith(service_prefixes)
        ],
        *[
            (base / _API / name)
            for name in _existing_names(base / _API)
            if name.startswith(api_prefixes)
        ],
    ]
    return tuple(dict.fromkeys(path.resolve(strict=False) for path in paths))


def _existing_names(directory: Path) -> list[str]:
    return [path.name for path in directory.iterdir() if path.is_file()]


def authorized_code_paths() -> tuple[str, ...]:
    root = _REPO
    return tuple(
        path.relative_to(root).as_posix() + ("/" if path.is_dir() else "")
        for path in code_scope(_agent_slug())
    )


def _resolve(path: str, *, create: bool = False) -> Path:
    scopes = code_scope(_agent_slug())
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise ValueError("代码路径必须是非空字符串")
    supplied = PurePosixPath(path.strip().replace("\\", "/"))
    if supplied.is_absolute() or ".." in supplied.parts:
        raise ValueError("代码路径必须是项目内的相对路径，不能包含 ..")
    if not supplied.parts or supplied.parts[0] == ".":
        raise ValueError("代码路径不能为空")
    if any(part.startswith(".") for part in supplied.parts) or supplied.name in _BLOCKED_NAMES:
        raise ValueError("不允许隐藏路径或凭据文件")
    candidates = []
    project_matches = []
    project_path = _REPO.joinpath(*supplied.parts)
    for scope in scopes:
        if scope.is_file():
            if project_path == scope:
                project_matches.append(scope)
            elif supplied.parts == (scope.name,):
                candidates.append(scope)
            continue
        if scope.is_dir() and project_path.is_relative_to(scope):
            project_matches.append(project_path)
        elif scope.is_dir():
            candidates.append(scope.joinpath(*supplied.parts))
    candidates = project_matches or candidates
    root = _REPO.resolve()
    resolved = []
    for candidate in candidates:
        cursor = candidate
        while cursor != _REPO:
            if cursor.is_symlink() or (hasattr(cursor, "is_junction") and cursor.is_junction()):
                raise ValueError("代码路径不能通过符号链接或 junction 越界")
            cursor = cursor.parent
        target = candidate.resolve(strict=False)
        if not target.is_relative_to(root):
            raise ValueError("代码路径越出项目边界或 junction")
        if not create and target.suffix.lower() not in _SUFFIXES:
            raise ValueError("只允许读取或修改声明的源码类型")
        if create and not target.is_dir() and target.suffix.lower() not in _SUFFIXES:
            raise ValueError("只允许创建声明的源码类型")
        cursor = target
        while cursor != root:
            if cursor.is_symlink():
                raise ValueError("代码路径不能通过符号链接或 junction 越界")
            if cursor.exists() and not (cursor.is_file() or cursor.is_dir()):
                raise ValueError("代码路径必须是普通文件或目录")
            cursor = cursor.parent
        resolved.append(target)
    existing = [target for target in resolved if target.is_file()]
    if len(existing) > 1:
        raise ValueError("代码路径在多个授权范围重复，请使用更具体的路径")
    if existing:
        return existing[0]
    if not create:
        raise FileNotFoundError("授权范围内未找到该代码文件")
    if not resolved:
        raise ValueError("该路径不属于当前 Agent 获准修改的代码范围")
    return resolved[0]


def read_code(path: str, max_bytes: int = _MAX_BYTES) -> dict:
    target = _resolve(path)
    if not 1 <= max_bytes <= _MAX_BYTES:
        raise ValueError(f"读取上限必须为 1-{_MAX_BYTES} 字节")
    content = target.read_bytes()[:max_bytes + 1]
    if len(content) > max_bytes:
        raise ValueError("代码文件超过本次读取上限，请缩小文件范围")
    return {
        "success": True,
        "path": target.relative_to(_REPO).as_posix(),
        "content": content.decode("utf-8"),
    }


def _atomic_replace(target: Path, content: str) -> None:
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8", newline="")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def edit_code(path: str, old_string: str, new_string: str) -> dict:
    target = _resolve(path)
    if not old_string:
        raise ValueError("old_string 不能为空")
    source = target.read_text(encoding="utf-8")
    occurrences = source.count(old_string)
    if occurrences != 1:
        return {"success": False, "updated": False, "error": f"old_string 必须唯一匹配，实际匹配 {occurrences} 处"}
    if old_string == new_string:
        return {"success": True, "updated": False, "message": "内容相同，文件未修改"}
    result = source.replace(old_string, new_string, 1)
    if len(result.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("修改后源码超过 512 KiB 上限")
    _atomic_replace(target, result)
    return {"success": True, "updated": True, "path": target.relative_to(_REPO).as_posix()}


def create_code(path: str, content: str) -> dict:
    # A new-file operation never overwrites existing user code. Existing files
    # must use edit_code's exact-match contract instead.
    if not isinstance(path, str):
        raise ValueError("代码路径必须是非空字符串")
    normalized = path.strip().replace("\\", "/")
    target = _resolve(normalized, create=True)
    if target.exists():
        raise FileExistsError("代码文件已存在，请用 code_edit_file 精确替换")
    if not content or len(content.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("新文件必须非空且不超过 512 KiB")
    # _resolve already checked the target and every existing ancestor. Do not
    # interpret each ancestor's directory name as a second source-file path.
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8", newline="") as handle:
        handle.write(content)
    return {"success": True, "created": True, "path": target.relative_to(_REPO).as_posix()}

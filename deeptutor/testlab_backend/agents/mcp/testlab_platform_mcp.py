"""dsh 的平台内置能力桥接（stdio，不是外部业务 MCP 服务）。

只提供原 agent 已有的平台知识库检索，以及限定到单文件 AGENTS.md 的编辑。
普通 dsh 文件工具继续保持 read-only；只有明确配置的模块代码范围可写。
在明确的 CLI 桥配置下，也可按本次 agent 分配注册一个原平台 CLI 工具。
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

mcp = FastMCP("testlab_platform", instructions="DeepTutor 平台知识库、长期记忆与受控模块代码编辑。")
_MEMORY_LOCK = asyncio.Lock()
_CODE_LOCK = asyncio.Lock()
_MAX_MEMORY_BYTES = 200_000

if os.environ.get("TESTLAB_ENABLE_CODE_EDIT") == "1":
    from deeptutor.testlab_backend.agents.mcp.agent_code_tools import (
        authorized_code_paths, create_code, edit_code, read_code,
    )

    @mcp.tool
    async def code_read_file(path: str) -> dict[str, Any]:
        """读取当前 Agent 模块范围内的 UTF-8 源码；path 是范围内的相对路径。"""
        try:
            return await asyncio.to_thread(read_code, path)
        except (OSError, RuntimeError, ValueError, UnicodeError) as exc:
            return {"success": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool
    async def code_edit_file(path: str, old_string: str, new_string: str) -> dict[str, Any]:
        """在模块范围内精确替换一个唯一片段，不执行生成的代码或终端命令。"""
        try:
            async with _CODE_LOCK:
                return await asyncio.to_thread(edit_code, path, old_string, new_string)
        except (OSError, RuntimeError, ValueError, UnicodeError) as exc:
            return {"success": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool
    async def code_create_file(path: str, content: str) -> dict[str, Any]:
        """仅在模块范围内创建新源码；绝不覆盖已有文件，不执行生成的代码。"""
        try:
            async with _CODE_LOCK:
                return await asyncio.to_thread(create_code, path, content)
        except (OSError, RuntimeError, ValueError, UnicodeError) as exc:
            return {"success": False, "error": f"{type(exc).__name__}: {exc}"}

    @mcp.tool
    async def code_edit_scope() -> dict[str, Any]:
        """列出当前模块可修改范围，不读取任何凭据或其他用户路径。"""
        try:
            return {"success": True, "agent": os.environ["TESTLAB_AGENT_SLUG"], "paths": authorized_code_paths()}
        except (OSError, RuntimeError, ValueError) as exc:
            return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


def _memory_path_from_env() -> Path:
    configured = os.environ.get("TESTLAB_MEMORY_FILE", "").strip()
    if not configured:
        raise RuntimeError("TESTLAB_MEMORY_FILE is not configured")
    return Path(configured).resolve()


def _memory_workspace_root() -> Path:
    configured = os.environ.get("TESTLAB_WORKSPACE_ROOT", "").strip()
    if not configured:
        raise RuntimeError("TESTLAB_WORKSPACE_ROOT is not configured")
    return Path(configured).resolve()


def _controlled_memory_path(requested: str) -> Path:
    if requested.replace("\\", "/") not in ("/memories/AGENTS.md", "memories/AGENTS.md"):
        raise ValueError("只允许编辑 /memories/AGENTS.md，禁止写入其他文件或技能")
    expected = _memory_path_from_env()
    if expected.name != "AGENTS.md" or expected.parent.name != "memories":
        raise RuntimeError("服务端长期记忆路径配置无效")
    if not expected.is_relative_to(_memory_workspace_root()):
        raise RuntimeError("长期记忆路径越出了本次用户的受控工作区")
    # 只检查受控根内部的组件；可信根之上的系统 junction 由部署方管理。
    workspace = _memory_workspace_root()
    relative = expected.relative_to(workspace)
    candidates = [workspace.joinpath(*relative.parts[:index])
                  for index in range(1, len(relative.parts) + 1)]
    if any(path.is_symlink() for path in candidates):
        raise FileNotFoundError("长期记忆文件或受控工作区内的父目录不能是符号链接")
    if not expected.is_file():
        raise FileNotFoundError("长期记忆文件不存在或不是受控的普通文件")
    return expected


def edit_controlled_memory(target: Path, old_string: str, new_string: str) -> dict[str, Any]:
    source = target.read_text(encoding="utf-8")
    if not old_string:
        raise ValueError("old_string 不能为空")
    occurrences = source.count(old_string)
    if occurrences != 1:
        return {
            "success": False,
            "error": f"old_string 必须唯一匹配，实际匹配 {occurrences} 处；文件未修改",
        }
    if old_string == new_string:
        return {"success": True, "updated": False, "message": "内容相同，无需修改"}
    result = source.replace(old_string, new_string, 1)
    if len(result.encode("utf-8")) > _MAX_MEMORY_BYTES:
        raise ValueError("长期记忆超过 200 KB 上限，请精简后再保存")
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(result, encoding="utf-8")
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return {
        "success": True,
        "updated": True,
        "path": "/memories/AGENTS.md",
        "message": "长期记忆已保存，下一次会话会携带最新内容",
    }


@mcp.tool
async def edit_file(path: str, old_string: str, new_string: str) -> dict[str, Any]:
    """精确替换长期记忆的一个唯一片段；path 只能是 /memories/AGENTS.md。

    不用于写测试脚本、技能或平台代码。临时任务信息和账号密码不写入记忆。
    """
    try:
        target = _controlled_memory_path(path)
        async with _MEMORY_LOCK:
            return await asyncio.to_thread(
                edit_controlled_memory, target, old_string, new_string
            )
    except (OSError, RuntimeError, ValueError) as exc:
        return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


if os.environ.get("TESTLAB_CLI_APPS"):
    from deeptutor.testlab_backend.agents._shared.dsh_cli_assets import read_child_access
    from deeptutor.testlab_backend.agents.mcp.testlab_platform_cli import invoke_authorized_cli

    _cli_apps, _cli_account, _cli_grants, _cli_exec = read_child_access()
    assert len(_cli_apps) == 1, "每个 CLI stdio 进程只能对应一个已分配的应用"
    _cli_apps, _cli_account, _cli_grants, _cli_exec = read_child_access()
    if len(_cli_apps) != 1:
        raise RuntimeError("每个 CLI stdio 进程只能对应一个已分配的应用")
    _cli_app_id = next(iter(_cli_apps))
    _cli_name = f"cli_{_cli_app_id}"

    from deeptutor.testlab_backend.agents._shared.dsh_cli_assets import (
        bind_current_account, current_authorized_apps,
    )
    from deeptutor.services.cli_apps.provider import build_app_tools
    with bind_current_account(_cli_account) as _owner:
        _tools = build_app_tools(current_authorized_apps(
            _owner, granted=(set(_cli_grants) if _cli_grants is not None else None),
            exec_allowed=_cli_exec, selected={_cli_app_id},
        ).apps)
    if len(_tools) != 1:
        raise RuntimeError("启动时授权或平台应用目录已变化，拒绝加载 CLI 桥")
    _definition = _tools[0].get_definition()

    @mcp.tool(
        name=_cli_name,
        description=_definition.description,
        annotations={"parameters": _definition.raw_parameters or {}},
    )
    async def run_cli_app(args: list[str], timeout_s: int | None = None) -> dict[str, Any]:
        """运行平台已安装且本次 agent 获准使用的 CLI 应用；不是 shell。

        args 逐元素传给应用；账户、工作目录和沙箱挂载由平台固定，不能通过参数改写。
        """
        return await invoke_authorized_cli(
            _cli_name, args, timeout_s,
            agent_slug=os.environ.get("TESTLAB_AGENT_SLUG", ""),
            app_id=_cli_app_id,
            account=_cli_account, grant_snapshot=_cli_grants,
            exec_snapshot=_cli_exec,
        )


if os.environ.get("TESTLAB_ENABLE_RAG") == "1":

    @mcp.tool
    async def rag_kb_query(query: str, kb_name: str | None = None) -> dict[str, Any]:
        """从平台知识库检索相关片段；不传 kb_name 时使用默认就绪知识库。"""
        from deeptutor.testlab_backend.agents.tools.mcp_plugins import PLATFORM_KB_TOOLS

        try:
            result = await PLATFORM_KB_TOOLS["rag"][0].ainvoke(
                {"query": query, "kb_name": kb_name}
            )
            payload = json.loads(result) if isinstance(result, str) else result
            return payload if isinstance(payload, dict) else {"result": payload}
        except Exception as exc:  # 工具错误返回模型，不能打死整个 dsh 会话
            return {"success": False, "error": f"{type(exc).__name__}: {exc}"}


if not os.environ.get("TESTLAB_CLI_APPS"):

    @mcp.tool
    async def testlab_platform_health() -> dict[str, Any]:
        """报告该进程的可控写入目标和知识库开关，不返回记忆内容。"""
        memory_path = (
            _memory_path_from_env() if os.environ.get("TESTLAB_MEMORY_FILE")
            else None if os.environ.get("TESTLAB_ENABLE_CODE_EDIT") == "1"
            else _memory_path_from_env()
        )
        return {
            "success": True,
            "memory_path": memory_path.name if memory_path is not None else None,
            "knowledge_enabled": os.environ.get("TESTLAB_ENABLE_RAG") == "1",
        }


if __name__ == "__main__":
    mcp.run(transport="stdio")

"""Offline quality checks for generated pytest files, never test execution."""

import ast
from collections.abc import Awaitable, Callable
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

from deeptutor.testlab_backend.services.subprocess_utils import ToolExecutionError, run_tool

ToolRunner = Callable[..., Awaitable[subprocess.CompletedProcess]]


class ScriptQualityError(ValueError):
    pass


def _meaningful_assert(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Find assertions outside nested/unreachable definitions, not just anywhere in an AST."""
    for statement in function.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if isinstance(statement, ast.If) and isinstance(statement.test, ast.Constant) and not statement.test.value:
            continue
        pending = [statement]
        while pending:
            node = pending.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                continue
            if isinstance(node, ast.Assert):
                if not isinstance(node.test, ast.Constant) or not bool(node.test.value):
                    return True
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and (node.func.id.startswith("assert_") or node.func.id == "assert_jsonpath"):
                    return True
                if isinstance(node.func, ast.Attribute) and node.func.attr.startswith("assert"):
                    return True
                if isinstance(node.func, ast.Attribute) and node.func.attr == "fail":
                    return False
            pending.extend(ast.iter_child_nodes(node))
    return False


def parse_collection(stdout: str) -> int:
    match = re.search(r"(?m)^(\d+) tests? collected(?:\s|$)", stdout)
    if not match:
        raise ScriptQualityError(f"隔离收集未返回可识别的统计：{stdout[-2000:]}")
    return int(match.group(1))


def analyze_pytest_source(code: str) -> dict[str, Any]:
    if len(code.encode("utf-8")) > 1_000_000:
        raise ScriptQualityError("生成脚本超过 1 MB，拒绝导入")
    try:
        tree = ast.parse(code)
        compile(tree, "<generated-test>", "exec")
    except SyntaxError as exc:
        raise ScriptQualityError(f"Python 语法错误（第 {exc.lineno} 行）：{exc.msg}") from exc
    tests = [
        node for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")
    ]
    if not tests:
        raise ScriptQualityError("未找到顶层 pytest 测试函数")
    missing = [node.name for node in tests if not _meaningful_assert(node)]
    if missing:
        raise ScriptQualityError(f"以下测试没有框架断言语句：{', '.join(missing)}")
    # Ordinary pytest imports and marks are required by real business scripts.
    # Only declarations that change collection/plugins are forbidden; collection
    # itself remains isolated with third-party plugin autoload disabled.
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)) and statement.name in {
            "pytest_configure", "pytest_collection_modifyitems",
        }:
            raise ScriptQualityError("生成脚本不得声明 pytest 收集钩子")
        if not isinstance(statement, (ast.Assign, ast.AnnAssign)):
            continue
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        for target in targets:
            names = (
                [item.id for item in target.targets]
                if isinstance(target, ast.Tuple)
                else [target.id if isinstance(target, ast.Name) else None]
            )
            if "pytest_plugins" in names:
                raise ScriptQualityError("生成脚本不得自定义 pytest 插件或收集行为")
    return {"tests": [test.name for test in tests], "static_assertions": "passed"}


async def validate_generated_script(
    code: str, python: str | None = None, timeout: int = 30,
    tool_runner: ToolRunner = run_tool, framework_root: Path | None = None,
) -> dict[str, Any]:
    """Collect one generated file with the existing apitest dependencies, not its conftest.

    Only pytest's collection protocol runs: test bodies, fixtures, login and logout
    functions never execute. Framework discovery skips platform I/O, while imported
    helper packages remain trusted repository code, not a general-purpose sandbox.
    """
    static = analyze_pytest_source(code)
    with tempfile.TemporaryDirectory(prefix="testlab-script-quality-") as raw_dir:
        directory = Path(raw_dir)
        target = directory / "test_generated.py"
        target.write_text(code, encoding="utf-8")
        empty_config = directory / "pytest-isolation.ini"
        empty_config.write_text("[pytest]\n", encoding="utf-8")
        environment = os.environ.copy()
        environment.update({
            "APITEST_LOGIN_PATH": "", "APITEST_LOGOUT_PATH": "",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTEST_ADDOPTS": "",
        })
        for key in (
            "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
            "APITEST_PLATFORM_TOKEN", "APITEST_PLATFORM_URL", "APITEST_ENV_DATASET",
            "APITEST_PROJECT_IDENTIFIER",
        ):
            environment.pop(key, None)
        # Generated tests legitimately import utils.assert_utils during pytest
        # discovery. Put the apitest root on the module path so utils/config
        # remain importable as packages. The empty config still prevents loading
        # the framework project's real conftest.
        root = framework_root or Path(__file__).resolve().parents[3] / "backend" / "workspace" / "apitest"
        if not root.resolve().is_dir():
            raise ScriptQualityError("apitest 框架根目录不存在，拒绝进行隔离收集")
        framework_paths = [
            path for name in ("utils", "config")
            if (path := root / name).is_dir()
        ]
        if not framework_paths:
            raise ScriptQualityError("apitest 框架依赖目录不存在，拒绝进行隔离收集")
        environment["PYTHONPATH"] = os.pathsep.join([
            str(root), environment.get("PYTHONPATH", ""),
        ])
        # Platform dataset discovery is an execution-time concern. A fixed unused
        # base URL prevents config import from probing it during --collect-only.
        environment["APITEST_BASE_URL"] = "http://127.0.0.1:9"
        interpreter = python or sys.executable
        if python is None:
            from deeptutor.runtime.source_python import source_python
            resolved, dependency_dirs = source_python(Path(__file__).resolve().parents[3])
            interpreter = str(resolved)
            environment["PYTHONPATH"] = os.pathsep.join([
                str(directory), *(str(path) for path in dependency_dirs), environment.get("PYTHONPATH", ""),
            ])
            environment["DEEPTUTOR_SOURCE_ROOT"] = str(Path(__file__).resolve().parents[3])
            wrapper = "import runpy,site,sys; [site.addsitedir(p) for p in sys.argv.pop(1).split('::') if p]; sys.argv=['pytest']+sys.argv[1:]; runpy.run_module('pytest',run_name='__main__')"
            interpreter_args = ["-c", wrapper, "::".join(str(path) for path in dependency_dirs)]
        else:
            interpreter_args = ["-m", "pytest"]
        command = [interpreter, *interpreter_args, "-c", str(empty_config),
                   "--collect-only", "-q", "--rootdir", str(directory), "--", str(target)]
        try:
            completed = await tool_runner(command, directory, timeout, env=environment)
        except ToolExecutionError as exc:
            raise ScriptQualityError(f"脚本收集执行异常，绝不按通过处理：{exc}") from exc
        if completed.returncode != 0:
            output = (completed.stderr or completed.stdout)[-2000:]
            raise ScriptQualityError(f"隔离收集失败，未运行任何测试函数：{output}")
        collected = parse_collection(completed.stdout)
        if collected is None or collected < len(static["tests"]):
            raise ScriptQualityError(f"隔离收集未确认全部测试函数：{completed.stdout[-2000:]}")
        return {
            **static, "collected": collected, "collection_conftest": "isolated",
            "collection_import": "apitest_root_packages",
            "collection_base_url": "unused_local_port_9",
            "test_executed": False,
        }

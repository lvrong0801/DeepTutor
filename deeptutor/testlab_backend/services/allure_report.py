"""
Allure 单文件报告生成

通过 npm 版 allure-commandline(backend/tools/allure,需本机 Java)把每次执行的
allure-results 生成 --single-file 的 index.html,报告页直接内嵌展示该文件。

路径布局(workspace/{apitest|webtest} 下):
    allure-results/{project_identifier}/{run_identifier}/   # 原始结果
    allure-reports/{project_identifier}/{run_identifier}/index.html  # 单文件报告
"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_APITEST_ROOT = _PROJECT_ROOT / "backend" / "workspace" / "apitest"
_WEBTEST_ROOT = _PROJECT_ROOT / "backend" / "workspace" / "webtest"
_PERFTEST_ROOT = _PROJECT_ROOT / "backend" / "workspace" / "perftest"
_ALLURE_DIST = (
    _PROJECT_ROOT / "backend" / "tools" / "allure" / "node_modules" / "allure-commandline" / "dist"
)

_GENERATE_TIMEOUT = 180
_ROOTS = {"apitest": _APITEST_ROOT, "webtest": _WEBTEST_ROOT, "perftest": _PERFTEST_ROOT}


def _root(kind: str, perf_category: str | None = None) -> Path:
    if kind == "perftest":
        from deeptutor.testlab_backend.services.perf_domains import workspace_root_for_domain
        return workspace_root_for_domain(perf_category)
    return _ROOTS.get(kind) or _APITEST_ROOT


def allure_cli_available() -> bool:
    return (_ALLURE_DIST / "lib").is_dir() and shutil.which("java") is not None


def run_results_dir(project_identifier: str, run_identifier: str, kind: str = "apitest", perf_category: str | None = None) -> Path:
    return _root(kind, perf_category) / "allure-results" / str(project_identifier) / str(run_identifier)


def resolve_report_file(report_path: str, kind: str = "apitest", perf_category: str | None = None) -> Path | None:
    """把 run.report_path(相对套件根)解析为安全的绝对路径。"""
    base = _root(kind, perf_category)
    try:
        candidate = (base / report_path).resolve()
        candidate.relative_to(base.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def generate_single_file_report(
    project_identifier: str,
    run_identifier: str,
    kind: str = "apitest",
    *,
    result_run_identifiers: list[str] | None = None,
    perf_category: str | None = None,
) -> str | None:
    """一次发布一次运行的单文件报告。

    result_run_identifiers 仅用于一次用户操作下的多个原子执行。它们的结果
    直接作为 Allure 输入，不逐脚本生成公开报告；父目录中的 junit 始终保留。
    """
    if not allure_cli_available():
        print("[Allure] 未检测到 allure-commandline 或 java,跳过报告生成(allure-results 已保留)")
        return None

    child_identifiers = list(dict.fromkeys(result_run_identifiers or [run_identifier]))
    results_dirs = [
        run_results_dir(project_identifier, child, kind, perf_category) for child in child_identifiers
    ]
    results_dirs = [
        directory for directory in results_dirs
        if directory.is_dir() and any(directory.glob("*-result.json"))
    ]
    if not results_dirs:
        print(f"[Allure] 无 allure 结果文件,跳过报告生成: {run_identifier}")
        return None

    out_dir = _root(kind, perf_category) / "allure-reports" / project_identifier / run_identifier
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        # --clean 清空整个输出目录。Web 的 junit.xml 与该报告同目录，因此
        # Allure 只能清理本次专用的兄弟临时目录，不能直接清理运行结果目录。
        with tempfile.TemporaryDirectory(
            prefix=f".{run_identifier}.allure-", dir=out_dir.parent,
        ) as temporary_dir:
            staging_dir = Path(temporary_dir)
            classpath = str(_ALLURE_DIST / "lib" / "*")
            cmd = [
                "java", "-cp", classpath, "io.qameta.allure.CommandLine",
                "generate", *(str(directory) for directory in results_dirs),
                "-o", str(staging_dir), "--clean", "--single-file",
            ]
            try:
                completed = subprocess.run(
                    cmd, capture_output=True, text=False, timeout=_GENERATE_TIMEOUT,
                )
            except Exception as exc:
                print(f"[Allure] 报告生成异常: {exc}")
                return None

            if completed.returncode != 0:
                err = (completed.stderr or b"").decode("utf-8", errors="replace")[-1000:]
                print(f"[Allure] 报告生成失败(rc={completed.returncode}): {err}")
                return None

            index_html = staging_dir / "index.html"
            if not index_html.is_file():
                print(f"[Allure] 报告文件缺失: {index_html}")
                return None
            # 只在完整报告就绪后替换公开 HTML；XML 与生成失败时的旧 HTML 均保留。
            os.replace(index_html, out_dir / "index.html")
    except OSError as exc:
        print(f"[Allure] 报告写入失败: {exc}")
        return None

    return f"allure-reports/{project_identifier}/{run_identifier}/index.html"

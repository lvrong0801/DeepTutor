"""Android 设备和环境检查工具。"""

import json
import os
import shutil
import subprocess
from pathlib import Path

from langchain_core.tools import tool

from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.services.midscene_service import midscene_env


def _safe_decode(data: bytes) -> str:
    for enc in ("utf-8", "gbk", "cp936"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _run_cmd(cmd: list[str], cwd: str | None = None, timeout: int = 30) -> dict:
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout, text=False)
        return {
            "success": proc.returncode == 0,
            "return_code": proc.returncode,
            "stdout": _safe_decode(proc.stdout),
            "stderr": _safe_decode(proc.stderr),
        }
    except Exception as exc:
        return {"success": False, "error": str(exc)}


@tool
async def check_android_environment() -> str:
    """检查 Android 自动化测试所需环境：node、npm、adb、workspace、Midscene 环境变量。"""
    workspace = Path(settings.android_workspace_root)
    workspace.mkdir(parents=True, exist_ok=True)
    for sub in ["tests", "reports", "artifacts", "test-cases", "plans"]:
        (workspace / sub).mkdir(parents=True, exist_ok=True)

    # 凭证与执行时注入同源:settings.midscene_model_*(空则回退 image_parser ARK),见 midscene_service
    midscene_cfg = midscene_env()
    result = {
        "success": True,
        "workspace": str(workspace.resolve()),
        "commands": {
            "node": shutil.which("node"),
            "npm": shutil.which("npm"),
            "adb": shutil.which("adb"),
        },
        "env": {
            "MIDSCENE_MODEL_API_KEY": bool(midscene_cfg.get("MIDSCENE_MODEL_API_KEY")),
            "MIDSCENE_MODEL_BASE_URL": midscene_cfg.get("MIDSCENE_MODEL_BASE_URL"),
            "MIDSCENE_MODEL_NAME": midscene_cfg.get("MIDSCENE_MODEL_NAME"),
            "MIDSCENE_ANDROID_DEVICE_ID": os.environ.get("MIDSCENE_ANDROID_DEVICE_ID"),
        },
    }
    result["adb_devices"] = _run_cmd(["adb", "devices", "-l"]) if result["commands"]["adb"] else {"success": False, "error": "adb 未安装或不在 PATH"}
    missing = [name for name, path in result["commands"].items() if not path]
    if missing:
        result["success"] = False
        result["missing_commands"] = missing
    if not result["env"]["MIDSCENE_MODEL_API_KEY"]:
        result["warnings"] = ["缺少 MIDSCENE_MODEL_API_KEY，Midscene AI 操作可能无法运行"]
    return json.dumps(result, ensure_ascii=False, indent=2)


@tool
async def list_android_devices() -> str:
    """列出当前 ADB 可见的 Android 设备/模拟器。"""
    if not shutil.which("adb"):
        return json.dumps({"success": False, "error": "adb 未安装或不在 PATH"}, ensure_ascii=False, indent=2)
    result = _run_cmd(["adb", "devices", "-l"])
    devices = []
    if result.get("stdout"):
        for line in result["stdout"].splitlines()[1:]:
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            devices.append({"id": parts[0], "status": parts[1] if len(parts) > 1 else "unknown", "raw": line})
    result["devices"] = devices
    return json.dumps(result, ensure_ascii=False, indent=2)



@tool
async def setup_android_workspace(overwrite: bool = False) -> str:
    """初始化 Android 测试 workspace：创建目录、复制 skills/android/templates、生成 package.json。"""
    workspace = Path(settings.android_workspace_root)
    workspace.mkdir(parents=True, exist_ok=True)
    for sub in ["tests", "reports", "artifacts", "test-cases", "plans"]:
        (workspace / sub).mkdir(parents=True, exist_ok=True)

    copied = []
    templates_root = Path(settings.android_skills_root) / "templates"
    if templates_root.exists():
        for template in templates_root.iterdir():
            if template.is_file():
                target = workspace / template.name
                if overwrite or not target.exists():
                    shutil.copyfile(template, target)
                    copied.append(str(target))

    package_json = workspace / "package.json"
    if overwrite or not package_json.exists():
        package_json.write_text(json.dumps({
            "name": "android-midscene-tests",
            "version": "0.1.0",
            "private": True,
            "type": "module",
            "scripts": {"test": "vitest run", "test:android": "vitest run tests --reporter default"},
            "dependencies": {
                "@midscene/android": "latest",
                "@midscene/core": "latest",
                "tsx": "latest",
                "typescript": "latest",
                "vitest": "latest"
            }
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        copied.append(str(package_json))

    return json.dumps({
        "success": True,
        "workspace": str(workspace.resolve()),
        "copied_or_created": copied,
        "next_steps": [
            "在 workspace 下执行 npm install",
            "配置 MIDSCENE_MODEL_API_KEY / MIDSCENE_MODEL_BASE_URL / MIDSCENE_MODEL_NAME",
            "连接 Android 设备并确认 adb devices 可见"
        ]
    }, ensure_ascii=False, indent=2)

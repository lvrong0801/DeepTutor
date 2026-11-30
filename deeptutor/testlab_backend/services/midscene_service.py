"""Midscene(火山引擎 ARK 视觉模型)统一接入

- 凭证来源:settings.midscene_model_*;为空时回退复用 image_parser_* 的 ARK 配置
  (见 app/config/settings.py 的 model_validator),不复制密钥、不改 .env。
- 环境变量:midscene JS SDK 读 OPENAI_API_KEY / OPENAI_BASE_URL / MIDSCENE_MODEL_NAME;
  @midscene/android 脚本与排查工具习惯读 MIDSCENE_MODEL_*,两份都注入。
- Web 兜底:workspace/midscene-bridge(node 桥)跑 @midscene/web 的 PlaywrightAgent,
  以自然语言指令推进/取证,供连续定位失败后的降级链路调用。
"""

import json
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from deeptutor.testlab_backend.config.settings import settings

BRIDGE_DIR = Path(__file__).resolve().parents[2] / "workspace" / "midscene-bridge"
DEFAULT_TIMEOUT_S = 180


def midscene_env() -> dict[str, str]:
    """输出给 node/vitest 子进程注入的 Midscene 环境变量;未配置返回 {}。"""
    if not settings.midscene_enabled:
        return {}
    key = settings.midscene_model_api_key or ""
    base = settings.midscene_model_api_base or ""
    name = settings.midscene_model_name or ""
    envs = {
        "OPENAI_API_KEY": key,
        "OPENAI_BASE_URL": base,
        "MIDSCENE_MODEL_API_KEY": key,
        "MIDSCENE_MODEL_BASE_URL": base,
        "MIDSCENE_MODEL_NAME": name,
    }
    # VLM 渠道旗标只对豆包系开(2026-11-10:midscene 模型切 kimi-k3 后
    # 全局硬编码 DOUBAO_VISION 会把 kimi 也当 doubao 协议走,报错)
    lower = name.lower()
    if "doubao" in lower or "seed" in lower:
        envs["MIDSCENE_USE_DOUBAO_VISION"] = "1"
    # midscene aiAct(动作规划)必须声明模型家族,否则报 Default model family is required
    # (2026-11-11 实案:kimi-k3 assert 能跑,act 全挂)。家族枚举见 @midscene/shared types.mjs。
    family = (
        "kimi3" if ("kimi-k3" in lower or "kimi3" in lower)
        else "kimi" if "kimi" in lower
        else "gemini" if "gemini" in lower
        else None
    )
    if family:
        envs["MIDSCENE_MODEL_FAMILY"] = family
    return envs


def bridge_status() -> dict[str, Any]:
    """桥安装与凭证状态,供预检工具透出。"""
    return {
        "bridge_dir": str(BRIDGE_DIR),
        "installed": (BRIDGE_DIR / "node_modules" / "@midscene" / "web").is_dir(),
        "model_configured": settings.midscene_enabled,
        "model_name": settings.midscene_model_name if settings.midscene_enabled else None,
    }


def run_web_action(
    *,
    mode: str,
    instruction: str,
    url: str,
    headless: bool = True,
    screenshot_path: Path | None = None,
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> dict[str, Any]:
    """同步执行 node 桥(mode=act/assert)。调用方自行 asyncio.to_thread。"""
    if mode not in ("act", "assert"):
        return {"success": False, "error": f"不支持的 mode: {mode}(仅 act/assert)"}
    if not bridge_status()["installed"]:
        return {
            "success": False,
            "error": f"midscene 桥未安装:在 {BRIDGE_DIR} 下执行 npm install 后重试",
        }
    env_add = midscene_env()
    if not env_add:
        return {
            "success": False,
            "error": "未配置 Midscene 视觉模型凭证(需 MIDSCENE_MODEL_* 或 image_parser ARK 配置)",
        }

    import os

    env = os.environ.copy()
    for k, v in env_add.items():
        env.setdefault(k, v)
    cmd = ["node", "bridge.mjs", mode, "--url", url, "--task", instruction]
    if screenshot_path:
        screenshot_path.parent.mkdir(parents=True, exist_ok=True)
        cmd += ["--screenshot", str(screenshot_path)]
    cmd += ["--headed"] if not headless else []

    started = datetime.now()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(BRIDGE_DIR),
            env=env,
            capture_output=True,
            timeout=timeout_s,
            text=False,
        )
    except subprocess.TimeoutExpired:
        return {"success": False, "error": f"midscene 执行超时({timeout_s}s)"}
    duration = (datetime.now() - started).total_seconds()

    for enc in ("utf-8", "gbk", "cp936"):
        try:
            stdout = (proc.stdout or b"").decode(enc)
            break
        except UnicodeDecodeError:
            stdout = (proc.stdout or b"").decode("utf-8", errors="replace")
    stderr_tail = ""
    if proc.stderr:
        stderr_tail = proc.stderr.decode("utf-8", errors="replace")[-2000:]

    payload: dict[str, Any] | None = None
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                payload = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    result: dict[str, Any] = {
        "success": bool(payload and payload.get("success")) and proc.returncode == 0,
        "duration_seconds": round(duration, 1),
        "log": stdout[-4000:],
    }
    if payload:
        result.update(payload)
    if stderr_tail:
        result["stderr_tail"] = stderr_tail
    if screenshot_path and screenshot_path.is_file():
        result["screenshot_path"] = str(screenshot_path)
    if not result["success"] and "error" not in result:
        result["error"] = (payload or {}).get("error") or f"node 桥返回码 {proc.returncode},{stderr_tail[-200:]}"
    return result

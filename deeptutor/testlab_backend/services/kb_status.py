"""知识库(RAG)可用性探测。

用例设计的「知识库检索」开关默认打开,但平台未必真的连得上:
必须区分「未登记知识库」「服务不可达」「密钥被拒」三种情况,
让前端在打开开关时就能给出准确提示,而不是等生成任务里静默跳过。

判定复用 LightRAG 服务原有的 probe(可达性 + API key 有效性),
不做任何写入,也不缓存结果——每次开关都拿实时状态。
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]
KB_CONFIG_PATH = REPO_ROOT / "data" / "knowledge_bases" / "kb_config.json"
PROBE_TIMEOUT = 8.0


def _load_ready_kbs() -> list[tuple[str, dict]]:
    try:
        payload = json.loads(KB_CONFIG_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except Exception as exc:  # 配置损坏不应让页面 500,而是明确告诉用户
        logger.warning("知识库配置读取失败: %s", type(exc).__name__)
        raise
    entries = (payload.get("knowledge_bases") or {})
    ready = [
        (name, cfg or {})
        for name, cfg in entries.items()
        if isinstance(cfg, dict) and str(cfg.get("status") or "") == "ready"
    ]
    # 平台检索默认取第一个 ready 的知识库,探测保持同一优先级
    return ready


async def check_knowledge_base_status() -> dict:
    """返回 {available, kb_name, server_url, reason, detail}。

    available=False 时 reason 是给用户看的一句话原因(可直接上屏)。
    """
    try:
        candidates = _load_ready_kbs()
    except Exception:
        return {
            "available": False,
            "kb_name": None,
            "server_url": None,
            "reason": "知识库配置读取失败,请到「知识库」页检查",
            "detail": None,
        }

    if not candidates:
        return {
            "available": False,
            "kb_name": None,
            "server_url": None,
            "reason": "平台还没有可用的知识库,请先到「知识库」页添加并确认状态为 ready",
            "detail": None,
        }

    from deeptutor.services.rag.pipelines.lightrag_server.probe import probe_server

    failures: list[str] = []
    for name, cfg in candidates:
        server_url = str(cfg.get("server_url") or "").strip()
        if not server_url:
            failures.append(f"{name}: 未配置 server_url")
            continue
        try:
            probe = await asyncio.wait_for(
                probe_server(server_url, str(cfg.get("api_key") or "")),
                timeout=PROBE_TIMEOUT,
            )
        except asyncio.TimeoutError:
            failures.append(f"{name}: 探测超时({PROBE_TIMEOUT:.0f}s)")
            continue
        except Exception as exc:
            failures.append(f"{name}: {type(exc).__name__}")
            continue
        if probe.ok:
            return {
                "available": True,
                "kb_name": name,
                "server_url": probe.base_url,
                "reason": None,
                "detail": " · ".join(
                    part for part in (
                        f"LightRAG {probe.core_version}" if probe.core_version else "",
                        "需要 API Key" if probe.auth_required else "免鉴权",
                    ) if part
                ) or None,
            }
        failures.append(f"{name}: {probe.error or '不可用'}")

    return {
        "available": False,
        "kb_name": candidates[0][0] if candidates else None,
        "server_url": None,
        "reason": "知识库服务不可用:" + "; ".join(failures[:2]),
        "detail": None,
    }


__all__ = ["check_knowledge_base_status", "KB_CONFIG_PATH"]

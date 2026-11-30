"""testlab 知识沉淀：用例创建记录。

**为什么不是直接写 DeepTutor 记忆/笔记本**——DeepTutor 的记忆与笔记本
是「LLM 提案 + 用户审」的产品（write_memory 有审批流），由工具直接码字
会绕过这层产品意图。沉淀因此落在 testlab 自己的 JSONL 里：

- 每条创建记录一行（时间/编号/名称/优先级/模块/来源）
- 工作台可回看；后续如需升格为记忆，由 LLM 读取 JSONL 后按记忆提案流程走

无论创建走的是原生 loop 工具、REST 代理，还是后续新增通道
（只要调的是 testlab 的用例创建端点），都会自然沉淀到这里。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_MAX_RECORDS = 500


def _store_path() -> Path:
    from deeptutor.runtime.home import get_runtime_data_root

    return get_runtime_data_root() / "user" / "testlab" / "creations.jsonl"


def record_creation(
    *,
    identifier: str,
    name: str,
    origin: str,
    priority: str = "",
    module: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    """追加一条用例创建记录。失败只记日志，绝不打断主流程。"""
    try:
        path = _store_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "identifier": identifier,
            "name": name,
            "origin": origin,
            "priority": priority,
            "module": module,
            **(extra or {}),
        }
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:  # noqa: BLE001 - 沉淀失败不能阻断主流程
        logger.warning("testlab 沉淀写入失败: %s", exc)


def recent_creations(limit: int = 50) -> list[dict[str, Any]]:
    """按时间倒序返回最近的创建记录。"""
    path = _store_path()
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    records: list[dict[str, Any]] = []
    for line in lines[-_MAX_RECORDS:]:
        try:
            row = json.loads(line)
            if isinstance(row, dict):
                records.append(row)
        except ValueError:
            continue
    return list(reversed(records))[: max(1, limit)]


__all__ = ["record_creation", "recent_creations"]

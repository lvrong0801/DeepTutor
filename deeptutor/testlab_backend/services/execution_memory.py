"""执行失败场景记忆(跨会话,全执行域共用)

事故背景:agent 对凭证错误/服务不可达这类"非脚本问题"没有刹车,反复重跑同一套件
(web 事故曾 6 分钟连跑 9 次)。本模块把 api/web/perf 执行器的失败场景按
(domain, target, category) 落到 workspace/failure-memory.json;同类失败在
48h 窗口内重复出现时,工具结果透出 memory_hint 强制模型先修根因再执行;
执行成功即清除该目标的记忆(环境恢复后不留误导)。

只记环境类根因(service_unreachable/env_config/auth/browser_env/runner_error)——
脚本类失败由自愈流程(修复→复跑 3 轮上限)处理,不入此记忆。
"""

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

_STORE = Path(__file__).resolve().parents[2] / "workspace" / "failure-memory.json"
_WINDOW = timedelta(hours=48)
_CAP = 200
_DETAIL_LIMIT = 300
_lock = threading.Lock()


def _load() -> list[dict[str, Any]]:
    if not _STORE.exists():
        return []
    try:
        data = json.loads(_STORE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def _save(entries: list[dict[str, Any]]) -> None:
    _STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _STORE.with_suffix(".tmp")
    tmp.write_text(json.dumps(entries[-_CAP:], ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_STORE)


def record_failure(domain: str, target: str, category: str, detail: str, identifier: str) -> None:
    """落一条失败场景记忆;domain=api/web/perf,target=项目|目标地址 复合键。"""
    with _lock:
        entries = _load()
        entries.append(
            {
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "domain": domain,
                "target": target,
                "category": category,
                "detail": (detail or "")[:_DETAIL_LIMIT],
                "identifier": identifier,
            }
        )
        _save(entries)


def clear_target(domain: str, target: str) -> None:
    """目标执行成功后调用:清除该目标全部失败记忆(环境已恢复,旧记忆会误导)。"""
    with _lock:
        _save([e for e in _load() if not (e["domain"] == domain and e["target"] == target)])


def category_count(domain: str, target: str, category: str) -> int:
    """48h 窗口内 (domain,target,category) 的记录数,用于连计阈值判断(如定位失败 n 连)。

    注意:这是"窗口内出现次数"而非严格意义的连续次数;调用方在执行成功时
    会 clear_target 清空目标记录,因此窗口内次数即近似"上次成功以来的连击数"。
    """
    cutoff = (datetime.now(timezone.utc) - _WINDOW).isoformat(timespec="seconds")
    with _lock:
        return sum(
            1
            for e in _load()
            if e["domain"] == domain
            and e["target"] == target
            and e["category"] == category
            and e["ts"] >= cutoff
        )


def repeat_hint(domain: str, target: str, category: str) -> str | None:
    """同类失败在 48h 内有历史记录时返回提醒文案,否则 None。"""
    cutoff = (datetime.now(timezone.utc) - _WINDOW).isoformat(timespec="seconds")
    with _lock:
        recent = [
            e
            for e in _load()
            if e["domain"] == domain
            and e["target"] == target
            and e["category"] == category
            and e["ts"] >= cutoff
        ]
    if not recent:
        return None
    last = recent[-1]
    return (
        f"失败场景记忆:该目标近 48h 已有 {len(recent)} 次同类失败({category},"
        f"最近一次 {last['ts']} 运行 {last.get('identifier') or '?'})。"
        "请先处理根因(环境/凭证/配置),不要反复发送同类执行;"
        "修复验证通过后此记忆自动清除"
    )

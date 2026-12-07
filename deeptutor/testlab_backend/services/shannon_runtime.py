"""Controller-side Shannon runtime port; all execution is default-deny."""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
import json
from pathlib import Path
import os

from deeptutor.engines.shannon.runner import execute, stop
from .shannon_results import EvidenceError


@dataclass(frozen=True)
class ExecutionObservation:
    phase: str
    status: str = "running"
    workflow_id: str | None = None


class ShannonRuntime:
    """The configured executable owns Docker/Temporal; it is never vendor code here."""

    def _require_enabled(self) -> None:
        if os.environ.get("TESTLAB_SHANNON_SIDECAR_ENABLED") != "true":
            raise RuntimeError("Shannon runtime 未显式启用，拒绝宿主机替代执行")

    async def execute(self, root: Path, task_id: str, arguments: list[str], **kwargs) -> AsyncIterator[ExecutionObservation]:
        self._require_enabled()
        yield ExecutionObservation("execution-submit")
        result = await execute(task_id, root, arguments, **kwargs)
        yield ExecutionObservation("reporting", result["status"], result["snapshot"].get("workflowId"))

    async def stop(self, *, task_id: str, root: Path, env: dict[str, str]) -> dict:
        self._require_enabled()
        return await stop(task_id, root, env=env)


def read_task_manifest(path: Path, *, task_id: str, execution_id: str, input_hash: str) -> dict:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
        raise EvidenceError("终态 manifest 不存在、类型错误或太大")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise EvidenceError("终态 manifest 不可读") from exc
    if (not isinstance(data, dict) or data.get("schema") != "testlab-shannon-adapter/v1"
            or data.get("task_id") != task_id or data.get("workspace") != task_id
            or data.get("execution_id") != execution_id or data.get("input_hash") != input_hash
            or data.get("status") not in {"completed", "partial", "failed", "stopped"}):
        raise EvidenceError("终态 manifest 与本次执行代次、受控输入或支持的状态不一致")
    return data

"""性能测试 Capability（方案 A：远程委托）。

委托给 ai-automatic-test-platform 的 ``perf_agent``：用自然语言管理性能
测试场景与压测运行（Locust / evalscope）。流程基类见
``deeptutor.testlab.remote_capability``。
"""

from __future__ import annotations

from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.testlab.capabilities.perf_test.config import PerfTestRequestConfig
from deeptutor.testlab.remote_capability import RemoteLangGraphCapability


class PerfTestCapability(RemoteLangGraphCapability):
    manifest = builtin_capability_manifest("perf_test")

    ASSISTANT_ID = "perf_agent"
    CONFIG_MODEL = PerfTestRequestConfig
    RUN_STAGE = "executing"

    def empty_requirement_message(self, zh: bool) -> str:
        return (
            "请先描述性能测试任务，例如：对 /api/orders 做 200 并发 5 分钟的基准压测。"
            if zh
            else "Describe the performance task, e.g.: baseline /api/orders at 200 VUs for 5 minutes."
        )


__all__ = ["PerfTestCapability", "PerfTestRequestConfig"]

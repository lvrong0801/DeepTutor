"""渗透测试 Capability（方案 A：远程委托 + 授权门）。

委托给 ai-automatic-test-platform 的 ``security_agent``。安全工具默认
带破坏性，远端 SecurityAgentContext 也要求 ``authorization_confirmed``
到位。本 Capability 在近端同样设门：config 显式授权 + 目标非空才放行，
否则给出操作指引而非黑盒执行。
"""

from __future__ import annotations

from typing import Any

from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.testlab.base_config import RemoteAgentRequestConfig
from deeptutor.testlab.capabilities.security_test.config import SecurityTestRequestConfig
from deeptutor.testlab.remote_capability import RemoteLangGraphCapability
from deeptutor.testlab.settings import TestlabSettings


class SecurityTestCapability(RemoteLangGraphCapability):
    manifest = builtin_capability_manifest("security_test")

    ASSISTANT_ID = "security_agent"
    CONFIG_MODEL = SecurityTestRequestConfig
    RUN_STAGE = "scanning"

    def empty_requirement_message(self, zh: bool) -> str:
        return (
            "请先描述渗透测试任务，例如：对 example.com 做一轮 OWASP Top10 快速扫描。"
            if zh
            else "Describe the pentest task, e.g.: run an OWASP Top 10 quick scan against example.com."
        )

    async def run(self, context, stream):  # noqa: ANN001
        # 授权门：先于一切远程调用；未授权不向远端发起任何请求
        cfg = SecurityTestRequestConfig.model_validate(context.config_overrides or {})
        zh = context.language.startswith("zh")
        if not cfg.authorization_confirmed:
            await stream.error(
                "渗透测试属于攻击性操作，发起前必须显式确认授权。\n"
                "请确认你对目标拥有合法渗透授权，并用 --config "
                "authorization_confirmed=true 重试。\n"
                "未经授权的渗透测试在多数法域内属于违法行为。"
                if zh
                else "Penetration testing is offensive and requires explicit authorization.\n"
                "Confirm you hold written authorization, then retry with "
                "--config authorization_confirmed=true.\n"
                "Unauthorized pentesting is illegal in most jurisdictions.",
                source=self.name,
                metadata={"code": "authorization_required", "retryable": False},
            )
            return
        if not cfg.target.strip():
            await stream.error(
                "请用 --config target=<域名|IP|URL> 指定渗透测试目标。"
                if zh
                else "Pass --config target=<domain|IP|URL> to specify the pentest target.",
                source=self.name,
                metadata={"code": "target_required", "retryable": True},
            )
            return
        await super().run(context, stream)

    def build_remote_context(
        self, cfg: RemoteAgentRequestConfig, settings: TestlabSettings
    ) -> dict[str, Any]:
        remote = super().build_remote_context(cfg, settings)
        if isinstance(cfg, SecurityTestRequestConfig):
            remote["target"] = cfg.target.strip()
            remote["authorization_confirmed"] = True  # 近端已审过授权门
        return remote


__all__ = ["SecurityTestCapability", "SecurityTestRequestConfig"]

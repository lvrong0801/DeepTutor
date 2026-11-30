"""Android 应用测试 Capability（方案 A：远程委托）。

委托给 ai-automatic-test-platform 的 ``android_agent``：Appium 驱动的安卓
App UI 测试设计与执行。设备/包名/APK 路径为可选输入——远端 context
全部带默认值，真要用哪台设备/包才传。

注意：AndroidAgentContext 不接收 enable_rag，SUPPORTS_RAG=False。
"""

from __future__ import annotations

from typing import Any

from deeptutor.runtime.bootstrap.builtin_capabilities import builtin_capability_manifest
from deeptutor.testlab.base_config import RemoteAgentRequestConfig
from deeptutor.testlab.capabilities.android_test.config import AndroidTestRequestConfig
from deeptutor.testlab.remote_capability import RemoteLangGraphCapability
from deeptutor.testlab.settings import TestlabSettings


class AndroidTestCapability(RemoteLangGraphCapability):
    manifest = builtin_capability_manifest("android_test")

    ASSISTANT_ID = "android_agent"
    CONFIG_MODEL = AndroidTestRequestConfig
    RUN_STAGE = "executing"
    SUPPORTS_RAG = False

    def empty_requirement_message(self, zh: bool) -> str:
        return (
            "请先描述安卓测试任务，例如：为 com.example.shop 首页设计冒烟用例。"
            "可用 --config app_package=/device_id=/apk_path 指定设备与包。"
            if zh
            else "Describe the Android testing task, e.g.: design a smoke suite for the com.example.shop home page."
            " Pass app_package/device_id/apk_path via --config when a specific target matters."
        )

    def build_remote_context(
        self, cfg: RemoteAgentRequestConfig, settings: TestlabSettings
    ) -> dict[str, Any]:
        remote = super().build_remote_context(cfg, settings)
        if isinstance(cfg, AndroidTestRequestConfig):
            # 不覆盖远端默认：用户没填的字段不下发
            if cfg.app_package.strip():
                remote["app_package"] = cfg.app_package.strip()
            if cfg.device_id.strip():
                remote["device_id"] = cfg.device_id.strip()
            if cfg.apk_path.strip():
                remote["apk_path"] = cfg.apk_path.strip()
        return remote


__all__ = ["AndroidTestCapability", "AndroidTestRequestConfig"]

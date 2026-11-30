"""android_test 的每请求配置模型（与 AndroidAgentContext 对齐）。"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from deeptutor.testlab.base_config import RemoteAgentRequestConfig


class AndroidTestRequestConfig(RemoteAgentRequestConfig):
    app_package: str = Field(
        default="",
        description="被测应用包名，如 com.example.app",
    )
    device_id: str = Field(
        default="",
        description="连接设备 id（adb devices 输出）",
    )
    apk_path: str = Field(
        default="",
        description="待安装/分析 APK 的路径（本地可访问）",
    )


def validate_android_test_config(
    raw_config: dict[str, Any] | None,
) -> AndroidTestRequestConfig:
    return AndroidTestRequestConfig.model_validate(raw_config or {})


__all__ = ["AndroidTestRequestConfig", "validate_android_test_config"]

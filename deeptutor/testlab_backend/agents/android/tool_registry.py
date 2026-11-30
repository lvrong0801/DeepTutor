"""Android Agent 工具注册表。"""

from typing import List
from langchain_core.tools import BaseTool

from deeptutor.testlab_backend.agents.android.tools import (
    check_android_environment,
    list_android_devices,
    setup_android_workspace,
    save_android_test_plan,
    save_android_test_cases,
    save_android_test_script,
    save_android_test_report,
    list_android_artifacts,
    get_android_artifact_content,
    download_android_script,
    execute_android_script,
    execute_android_scenario,
)


from deeptutor.testlab_backend.agents.base.infra_tools import get_infra_tools


def get_local_tools() -> List[BaseTool]:
    """获取 Android Agent 本地工具。"""
    return get_infra_tools() + [
        check_android_environment,
        list_android_devices,
        setup_android_workspace,
        save_android_test_plan,
        save_android_test_cases,
        save_android_test_script,
        save_android_test_report,
        list_android_artifacts,
        get_android_artifact_content,
        download_android_script,
        execute_android_script,
        execute_android_scenario,
    ]


ARTIFACT_TOOLS = [
    save_android_test_plan,
    save_android_test_cases,
    save_android_test_script,
    save_android_test_report,
    list_android_artifacts,
    get_android_artifact_content,
]

DEVICE_TOOLS = [check_android_environment, list_android_devices]
EXECUTION_TOOLS = [download_android_script, execute_android_script]

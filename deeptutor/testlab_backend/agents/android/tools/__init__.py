"""Android Agent 工具集合。"""

from deeptutor.testlab_backend.agents.android.tools.artifact_tools import (
    save_android_test_plan,
    save_android_test_cases,
    save_android_test_script,
    save_android_test_report,
    get_android_artifact_content,
    list_android_artifacts,
)
from deeptutor.testlab_backend.agents.android.tools.device_tools import (
    check_android_environment,
    list_android_devices,
    setup_android_workspace,
)
from deeptutor.testlab_backend.agents.android.tools.execution_tools import (
    download_android_script,
    execute_android_script,
)
from deeptutor.testlab_backend.agents.android.tools.scenario_execution_tools import execute_android_scenario

__all__ = [
    "save_android_test_plan",
    "save_android_test_cases",
    "save_android_test_script",
    "save_android_test_report",
    "get_android_artifact_content",
    "list_android_artifacts",
    "check_android_environment",
    "list_android_devices",
    "setup_android_workspace",
    "download_android_script",
    "execute_android_script",
    "execute_android_scenario",
]

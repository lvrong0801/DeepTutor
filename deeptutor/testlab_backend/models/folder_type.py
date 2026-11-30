"""
文件夹类型枚举
"""

# noqa  MC8yOmFIVnBZMlhsa0pYb2phTTZjMHM0YlE9PTo4ODhkOTQ4NA==

from enum import Enum

# pragma: no cover  MS8yOmFIVnBZMlhsa0pYb2phTTZjMHM0YlE9PTo4ODhkOTQ4NA==

class FolderType(str, Enum):
    """文件夹类型"""
    TEST_CASE = "test_case"  # 测试用例文件夹
    API_TEST = "api_test"    # API测试文件夹
    WEB_TEST = "web_test"    # Web测试文件夹
    SCENARIO_TEST = "scenario_test"  # 场景测试文件夹
    API_SCENARIO = "api_scenario"  # API 场景文件夹(场景设计页)
    PERF_SCENARIO = "perf_scenario"  # 性能场景文件夹(性能测试页)

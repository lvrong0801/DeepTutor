"""
执行引擎内部数据模型

定义 runner 和 executor 之间传递的结果结构，与 ORM 模型解耦。
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""


from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass
class RunnerResult:
    """单次脚本运行的原始结果"""
# noqa  MC8yOmFIVnBZMlhsa0pYb2phTTZVVUo0ZVE9PTowZjgwOWZiYw==

    success: bool
    stdout: str = ""
    stderr: str = ""
    returncode: int = 0
    report_path: Optional[str] = None
    duration_ms: int = 0
    error_message: Optional[str] = None
    result_summary: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ExecutionResult:
    """作业级执行结果（写入 TestRunScriptJob）"""
# noqa  MS8yOmFIVnBZMlhsa0pYb2phTTZVVUo0ZVE9PTowZjgwOWZiYw==

    success: bool
    status: str  # JobStatus 枚举值
    duration_ms: int = 0
    error_message: Optional[str] = None
    stdout: str = ""
    stderr: str = ""
    report_path: Optional[str] = None
    result_summary: Dict[str, Any] = field(default_factory=dict)
    detail_run_id: Optional[str] = None  # API test run ID / scenario run ID

"""REST 与 Agent 共用的调度目标及参数校验。

校验只读目标表；HTTP 层负责将校验错误转换为响应，Agent 返回结构化错误。
"""

from typing import Any
from uuid import UUID

from sqlalchemy import select

from deeptutor.testlab_backend.models.android_test import AndroidTestScenario
from deeptutor.testlab_backend.models.api_scenario import APIScenario
from deeptutor.testlab_backend.models.dataset import Dataset
from deeptutor.testlab_backend.models.perf_test import PerfScenario
from deeptutor.testlab_backend.models.test_scenario import TestScenario
from deeptutor.testlab_backend.models.web_function import WebSubFunction

MODULE_TARGETS = {
    "api": ("api_scenarios", "test_scenarios"),
    "web": ("sub_functions",),
    "perf": ("scenarios",),
    "android": ("scenarios",),
}
_TARGET_MODELS = {
    ("api", "api_scenarios"): APIScenario,
    ("api", "test_scenarios"): TestScenario,
    ("web", "sub_functions"): WebSubFunction,
    ("perf", "scenarios"): PerfScenario,
    ("android", "scenarios"): AndroidTestScenario,
}


def normalize_target_config(module: str, target_type: str, target_config: Any) -> list[str]:
    """校验调度参数，并在提交前阻断无意义或错误的配置。"""
    errors = []
    if not isinstance(target_config, dict):
        return ["执行参数必须为对象"]
    if module == "android":
        timeout = target_config.get("timeout", 300)
        if isinstance(timeout, bool) or not isinstance(timeout, int) or not 1 <= timeout <= 3600:
            errors.append("Android 调度 timeout 范围为 1~3600 秒整数")
        device_id = target_config.get("device_id")
        if device_id is not None and (not isinstance(device_id, str) or len(device_id.strip()) > 255):
            errors.append("Android 调度 device_id 必须为不超过 255 字符的字符串或空值")
    elif "device_id" in target_config or "timeout" in target_config:
        errors.append("device_id 与 timeout 仅可用于 Android 调度")
    if target_config.get("dataset_name") is not None:
        dataset_name = target_config["dataset_name"]
        if target_type != "test_scenarios":
            errors.append("dataset_name 仅可用于 API 编排场景")
        elif not isinstance(dataset_name, str) or not dataset_name.strip():
            errors.append("dataset_name 必须为空白字符以外的字符串")
    return errors


def validate_trigger(trigger_type: str) -> list[str]:
    return [] if trigger_type in ("cron", "interval", "once") else [f"未知触发器: {trigger_type}"]


def validate_name(name: Any) -> list[str]:
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
        return ["任务名称必须为 1~200 个非空字符"]
    return []


async def validate_schedule(db, project, *, module: str, target_type: str, target_ids: Any,
                            target_config: Any, trigger_type: str) -> list[str]:
    """一次性完整校验目标归属，避免出现跨项目或重复选择的调度任务。"""
    errors = validate_trigger(trigger_type)
    targets = MODULE_TARGETS.get(module)
    if not targets:
        return errors + [f"未知模块: {module}(可用: api/web/perf/android)"]
    if target_type not in targets:
        return errors + [f"module={module} 不支持的 target_type: {target_type}"]
    errors.extend(normalize_target_config(module, target_type, target_config))
    if not isinstance(target_ids, list) or not target_ids:
        errors.append("至少选择一个执行目标")
        return errors
    if len(target_ids) > 200:
        errors.append("单次调度最多选择 200 个目标")
        return errors
    parsed = []
    duplicate_found = False
    for value in target_ids:
        try:
            target_id = UUID(str(value))
            if target_id in parsed:
                duplicate_found = True
            else:
                parsed.append(target_id)
        except (ValueError, TypeError, AttributeError):
            errors.append(f"目标 id 非法: {value!r}")
    if duplicate_found:
        errors.append("执行目标不能重复选择")
    if errors:
        return errors
    model = _TARGET_MODELS[(module, target_type)]
    rows = (await db.execute(select(model.id).where(
        model.id.in_(parsed), model.project_id == project.id,
    ))).scalars().all()
    missing = sorted(set(parsed) - set(rows), key=str)
    if missing:
        errors.append(f"目标不存在或不属于当前项目: {[str(value) for value in missing]}")
    if target_type == "test_scenarios" and isinstance(target_config, dict) and target_config.get("dataset_name") is not None:
        dataset_name = str(target_config["dataset_name"]).strip()
        if not dataset_name:
            errors.append("dataset_name 不能为空字符串")
        else:
            dataset = (await db.execute(select(Dataset.id).where(
                Dataset.project_id == project.id,
                Dataset.module == "api",
                Dataset.kind == "json",
                Dataset.name == dataset_name,
            ))).scalar_one_or_none()
            if not dataset:
                errors.append(f"API 环境数据集不存在或不属于当前项目: {dataset_name}")
    return errors

"""
API 路由模块

注册用例设计、API 自动化测试、Web 自动化测试及运行/结果/附件/配置等支撑路由。
"""

from fastapi import APIRouter

from .v2 import (
    admin_users,
    android_devices,
    android_tests,
    api_case_gen,
    api_contract,
    api_endpoints,
    api_tests,
    api_tests_extended,
    attachments,
    auth,
    bsk_daemon,
    configurations,
    datasets,
    documents,
    folders,
    gitnexus,
    gpu_monitor,
    grafana,
    infra_targets,
    llm_env_profiles,
    pentests,
    pentest_shannon,
    perf_tests,
    perf_workers,
    project_members,
    projects,
    reports,
    scenarios,
    scheduled_tasks,
    skill_store,
    mcp_servers,
    testcase_gen,
    test_cases,
    test_plans,
    test_results,
    test_runs,
    users,
    web_functions,
    web_tests,
)

# 创建 API v2 路由
api_router = APIRouter(prefix="/api/v2")

# 基础域
api_router.include_router(projects.router, tags=["项目管理"])
api_router.include_router(folders.router, tags=["文件夹管理"])
api_router.include_router(test_cases.router, tags=["测试用例管理"])
api_router.include_router(testcase_gen.router, tags=["AI 用例设计"])
api_router.include_router(auth.router, tags=["认证管理"])
api_router.include_router(users.router, tags=["用户管理"])
api_router.include_router(admin_users.router, tags=["admin-users"])
api_router.include_router(project_members.router, tags=["project-members"])

# 测试运行/结果/计划
api_router.include_router(test_plans.router, tags=["测试计划管理"])
api_router.include_router(test_runs.router, tags=["测试运行管理"])
api_router.include_router(test_results.router, tags=["测试结果管理"])
api_router.include_router(reports.router, tags=["测试报告统计"])

# 附件与配置
api_router.include_router(attachments.test_case_attachments_router, tags=["附件管理"])
api_router.include_router(attachments.test_result_attachments_router, tags=["附件管理"])
api_router.include_router(attachments.attachments_router, tags=["附件管理"])
api_router.include_router(configurations.router, tags=["配置管理"])
api_router.include_router(documents.router, tags=["文档管理"])
api_router.include_router(datasets.router, tags=["测试数据集"])

# API 自动化测试
api_router.include_router(api_tests.router, tags=["API 测试管理"])
api_router.include_router(api_tests_extended.router, tags=["API 测试扩展"])
api_router.include_router(api_endpoints.router, tags=["API 端点管理"])
from deeptutor.testlab_backend.api.v2 import api_case_progress

api_router.include_router(api_case_gen.router, tags=["API 用例设计"])
api_router.include_router(api_case_progress.router, tags=["API 用例生成进度"])
api_router.include_router(api_contract.router, tags=["API 契约质量"])
api_router.include_router(scenarios.router, prefix="/scenarios", tags=["场景测试管理"])

# Web 自动化测试
api_router.include_router(web_tests.router, tags=["Web 测试管理"])
api_router.include_router(web_functions.router, tags=["Web 功能管理"])

# 性能测试
api_router.include_router(perf_tests.router, tags=["性能测试"])
api_router.include_router(perf_workers.router, tags=["压测机配置"])
api_router.include_router(llm_env_profiles.router, tags=["LLM 环境凭证档案"])
api_router.include_router(infra_targets.router, tags=["基础设施工具库"])
api_router.include_router(gpu_monitor.router, tags=["GPU 监控"])

# APP 测试与渗透测试
api_router.include_router(android_tests.router, tags=["Android 测试"])
api_router.include_router(android_devices.router, tags=["Android 设备"])
api_router.include_router(pentests.router, tags=["渗透测试"])
api_router.include_router(pentest_shannon.router, tags=["Shannon 独立源码知情动态利用引擎"])

# 全栈分析
api_router.include_router(gitnexus.router, tags=["全栈分析"])

# Grafana 大屏代理(嵌入 27 个 dashboard 共享,先登录再 iframe 进 proxy 路径)
api_router.include_router(grafana.router, tags=["Grafana 大屏"])

# 技能库与 MCP 服务库
api_router.include_router(skill_store.router, prefix="/skill-store", tags=["技能库"])
api_router.include_router(mcp_servers.router, prefix="/mcp-servers", tags=["MCP 服务库"])

# BrowserSkill daemon 控制(独立于 WorkBuddy 沙箱,前端按钮入口)
api_router.include_router(bsk_daemon.router, prefix="/bsk-daemon", tags=["BrowserSkill daemon"])

# 定时测试任务(跨模块调度)
api_router.include_router(scheduled_tasks.router, tags=["定时任务"])

__all__ = ["api_router"]

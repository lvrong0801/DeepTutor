"""
测试计划 API 路由

提供测试计划相关的 RESTful API 接口
参考: https://www.browserstack.com/docs/test-management/api-reference/test-plans
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""

# pylint: disable  MC80OmFIVnBZMlhsa0pYb2phTTZhVTk1Vmc9PTo4MTRjN2YzOQ==

from typing import Optional
from fastapi import APIRouter, Query, status
from deeptutor.testlab_backend.api.deps import (
    TestPlanServiceDep,
    PaginationDep,
    DbSessionDep,
)
from deeptutor.testlab_backend.schemas.common import SuccessResponse
from deeptutor.testlab_backend.schemas.pagination import PaginatedResponse, PaginationInfo
from deeptutor.testlab_backend.schemas.test_plan import (
    TestPlanCreate,
    TestPlanUpdate,
    TestPlanInfo,
    TestPlanListInfo,
    TestRunBrief,
)
router = APIRouter(
    prefix="/projects/{project_identifier}/test-plans",
    tags=["测试计划"],
)


@router.get(
    "",
    response_model=PaginatedResponse[TestPlanListInfo],
    summary="获取测试计划列表",
    description="获取项目下的所有测试计划，支持分页",
)
async def list_test_plans(
    project_identifier: str,
    service: TestPlanServiceDep,
    pagination: PaginationDep,
) -> PaginatedResponse[TestPlanListInfo]:
    """
    获取测试计划列表
    
    - **project_identifier**: 项目标识符，如 PR-1
    """
    items, total = await service.get_test_plans(
        project_identifier,
        offset=pagination.offset,
        limit=pagination.limit,
    )
    return PaginatedResponse(
        success=True,
        data=items,
        pagination=PaginationInfo(
            total=total,
            page=pagination.page,
            page_size=pagination.limit,
        ),
    )


@router.get(
    "/tree",
    response_model=SuccessResponse[list],
    summary="获取项目测试计划树全量(flat)",
    description="返回项目下所有测试计划的扁平列表(带 parent_id),前端按 parent_id 自构树;一次拿全,不分页",
)
async def get_test_plans_tree(
    project_identifier: str,
    service: TestPlanServiceDep,
) -> SuccessResponse[list]:
    """fastAPI 路由顺序敏感:/tree 必须在 /{test_plan_identifier} 之前注册,否则 'tree' 会被当成 identifier"""
    items, _total = await service.get_test_plans(project_identifier, offset=0, limit=500)
    return SuccessResponse(
        success=True,
        data=[item.model_dump(mode="json") for item in items],
    )


@router.get(
    "/{test_plan_identifier}",
    response_model=SuccessResponse[TestPlanInfo],
    summary="获取测试计划详情",
    description="根据标识符获取测试计划详情，包含关联的测试运行信息",
)
async def get_test_plan(
    project_identifier: str,
    test_plan_identifier: str,
    service: TestPlanServiceDep,
) -> SuccessResponse[TestPlanInfo]:
    """
    获取测试计划详情

    - **project_identifier**: 项目标识符，如 PR-1
    - **test_plan_identifier**: 测试计划标识符，如 TP-1
    """
    test_plan = await service.get_test_plan(project_identifier, test_plan_identifier)
    return SuccessResponse(success=True, data=test_plan)

# type: ignore  MS80OmFIVnBZMlhsa0pYb2phTTZhVTk1Vmc9PTo4MTRjN2YzOQ==

@router.post(
    "",
    response_model=SuccessResponse[TestPlanInfo],
    status_code=status.HTTP_201_CREATED,
    summary="创建测试计划",
    description="在项目中创建新的测试计划",
)
async def create_test_plan(
    project_identifier: str,
    data: TestPlanCreate,
    service: TestPlanServiceDep,
    db: DbSessionDep,
) -> SuccessResponse[TestPlanInfo]:
    """
    创建测试计划
    
    - **project_identifier**: 项目标识符，如 PR-1
    - **name**: 测试计划名称（必填）
    - **description**: 测试计划描述（可选）
    - **start_date**: 开始日期（可选）
    - **end_date**: 结束日期（可选）
    """
    test_plan = await service.create_test_plan(project_identifier, data)
    await db.commit()
    return SuccessResponse(success=True, data=test_plan)

# pylint: disable  Mi80OmFIVnBZMlhsa0pYb2phTTZhVTk1Vmc9PTo4MTRjN2YzOQ==

@router.post(
    "/{test_plan_identifier}/update",
    response_model=SuccessResponse[TestPlanInfo],
    summary="更新测试计划",
    description="更新测试计划信息（使用 POST 方法，符合 BrowserStack API 规范）",
)
async def update_test_plan(
    project_identifier: str,
    test_plan_identifier: str,
    data: TestPlanUpdate,
    service: TestPlanServiceDep,
    db: DbSessionDep,
) -> SuccessResponse[TestPlanInfo]:
    """
    更新测试计划
    
    - **project_identifier**: 项目标识符，如 PR-1
    - **test_plan_identifier**: 测试计划标识符，如 TP-1
    """
    test_plan = await service.update_test_plan(
        project_identifier, test_plan_identifier, data
    )
    await db.commit()
    return SuccessResponse(success=True, data=test_plan)


# 注意: BrowserStack 官方 API 不含以下三个端点,但本平台的 TestPlan 是真实业务实体(计划+子计划+TestRun 挂载),
# 需要 DELETE/close/tree 三件套才能让前端闭环。(2026-11-15 用户钦定:把真 TestPlan 补出来)

# pragma: no cover  My80OmFIVnBZMlhsa0pYb2phTTZhVTk1Vmc9PTo4MTRjN2YzOQ==


@router.delete(
    "/{test_plan_identifier}",
    response_model=SuccessResponse[dict],
    summary="删除测试计划",
    description="删除指定测试计划;子计划会被一并删除(TestPlan.parent 同 cascade='all' 已级联)",
)
async def delete_test_plan(
    project_identifier: str,
    test_plan_identifier: str,
    service: TestPlanServiceDep,
    db: DbSessionDep,
) -> SuccessResponse[dict]:
    """删除测试计划(子计划级联删除;挂着的 TestRun 的 test_plan_id 会被 SET NULL)"""
    await service.delete_test_plan(project_identifier, test_plan_identifier)
    await db.commit()
    return SuccessResponse(success=True, data={"identifier": test_plan_identifier, "deleted": True})


@router.post(
    "/{test_plan_identifier}/close",
    response_model=SuccessResponse[TestPlanInfo],
    summary="关闭测试计划",
    description="把 active_state 置为 CLOSED,不再能被新 TestRun 挂载;已有 TestRun 不受影响",
)
async def close_test_plan(
    project_identifier: str,
    test_plan_identifier: str,
    service: TestPlanServiceDep,
    db: DbSessionDep,
) -> SuccessResponse[TestPlanInfo]:
    test_plan = await service.close_test_plan(project_identifier, test_plan_identifier)
    await db.commit()
    return SuccessResponse(success=True, data=test_plan)


@router.get(
    "/{test_plan_identifier}/test-runs",
    response_model=PaginatedResponse[TestRunBrief],
    summary="获取测试计划关联的测试运行",
    description="获取测试计划中关联的所有测试运行列表",
)
async def list_test_plan_test_runs(
    project_identifier: str,
    test_plan_identifier: str,
    service: TestPlanServiceDep,
    pagination: PaginationDep,
) -> PaginatedResponse[TestRunBrief]:
    """
    获取测试计划关联的测试运行列表

    - **project_identifier**: 项目标识符，如 PR-1
    - **test_plan_identifier**: 测试计划标识符，如 TP-1
    """
    items, total = await service.get_test_runs(
        project_identifier,
        test_plan_identifier,
        offset=pagination.offset,
        limit=pagination.limit,
    )
    return PaginatedResponse(
        success=True,
        data=items,
        pagination=PaginationInfo(
            total=total,
            page=pagination.page,
            page_size=pagination.limit,
        ),
    )


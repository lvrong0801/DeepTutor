"""
Web 功能和子功能管理 API

提供 Web 功能和子功能的 CRUD 操作接口
"""
"""
版权所有 (c) 2023-2026 北京慧测信息技术有限公司(但问智能) 保留所有权利。

本代码版权归北京慧测信息技术有限公司(但问智能)所有，仅用于学习交流目的，未经公司商业授权，
不得用于任何商业用途，包括但不限于商业环境部署、售卖或以任何形式进行商业获利。违者必究。

授权商业应用请联系微信：huice666
"""

# type: ignore  MC80OmFIVnBZMlhsa0pYb2phTTZRMHhvTnc9PTplNDAwMmJjOQ==

import logging
from typing import Literal, Optional

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel

logger = logging.getLogger(__name__)

from deeptutor.testlab_backend.api.deps import (
    WebFunctionServiceDep,
    PaginationDep,
    CurrentUserDep,
)
from deeptutor.testlab_backend.schemas.common import SuccessResponse


# ============ 请求模型 ============

class CreateWebFunctionRequest(BaseModel):
    """创建 Web 功能请求"""
    display_name: str
    name: str
    folder_id: Optional[str] = None
    description: Optional[str] = None
    base_url: Optional[str] = None
    business_module: Optional[str] = None
    navigation: Optional[dict] = None
    pages: Optional[list] = None
    tags: Optional[list] = None
    custom_config: Optional[dict] = None
    sort_order: int = 0


class UpdateWebFunctionRequest(BaseModel):
    """更新 Web 功能请求"""
    display_name: Optional[str] = None
    name: Optional[str] = None
    folder_id: Optional[str] = None  # null 表示移出文件夹(向上归属到根)
    description: Optional[str] = None
    base_url: Optional[str] = None
    business_module: Optional[str] = None
    navigation: Optional[dict] = None
    pages: Optional[list] = None
    tags: Optional[list] = None
    custom_config: Optional[dict] = None
    sort_order: Optional[int] = None


class CreateWebSubFunctionRequest(BaseModel):
    """创建 Web 子功能请求"""
    function_id: str
    display_name: str
    name: str
    folder_id: Optional[str] = None
    description: Optional[str] = None
    test_type: str = "functional"
    target_pages: Optional[list] = None
    test_scenario: Optional[str] = None
    test_data: Optional[dict] = None
    expected_results: Optional[list] = None
    priority: str = "medium"
    tags: Optional[list] = None
    custom_config: Optional[dict] = None
    sort_order: int = 0

# pylint: disable  MS80OmFIVnBZMlhsa0pYb2phTTZRMHhvTnc9PTplNDAwMmJjOQ==

class WebSubFunctionOrderItem(BaseModel):
    """排序前的场景身份与当前版本位置，由原子服务负责校验。"""

    id: str
    sort_order: str


class WebSubFunctionOrderRequest(BaseModel):
    """同一分组内的完整排序请求，不接受逐项覆盖其他场景。"""

    folder_id: Optional[str] = None
    function_id: Optional[str] = None
    items: list[WebSubFunctionOrderItem]


class DeleteWebSubFunctionRequest(BaseModel):
    """明确确认删除当前项目中的场景及其专属成果"""
    confirm: bool = False
    expected_identifier: Optional[str] = None


class UpdateWebSubFunctionRequest(BaseModel):
    """更新 Web 子功能请求"""
    display_name: Optional[str] = None
    name: Optional[str] = None
    folder_id: Optional[str] = None  # null 表示移出文件夹(向上归属到根)
    description: Optional[str] = None
    test_type: Optional[str] = None
    target_pages: Optional[list] = None
    test_scenario: Optional[str] = None
    test_data: Optional[dict] = None
    expected_results: Optional[list] = None
    priority: Optional[str] = None
    tags: Optional[list] = None
    custom_config: Optional[dict] = None
    sort_order: Optional[int] = None


# ============ 路由定义 ============

router = APIRouter(prefix="/projects/{project_identifier}/web-functions")


# ============ Web 功能管理接口 ============

@router.post(
    "",
    response_model=SuccessResponse,
    summary="创建 Web 功能",
    description="创建新的 Web 功能定义",
)
async def create_web_function(
    project_identifier: str,
    request: CreateWebFunctionRequest,
    service: WebFunctionServiceDep,
):
    """创建 Web 功能"""
    result = await service.create_web_function(
        project_identifier=project_identifier,
        **request.model_dump(),
    )

    return SuccessResponse(data=result, message="Web 功能创建成功")


@router.get(
    "",
    response_model=SuccessResponse,
    summary="获取 Web 功能列表",
    description="获取项目下的所有 Web 功能列表，支持搜索和过滤",
)
async def list_web_functions(
    project_identifier: str,
    service: WebFunctionServiceDep,
    pagination: PaginationDep,
    folder_id: Optional[str] = Query(None, description="文件夹 ID 过滤"),
    unfiled: bool = Query(False, description="只返回未归档(根目录)的功能"),
    search: Optional[str] = Query(None, description="搜索关键词"),
):
    """获取 Web 功能列表"""
    result = await service.list_web_functions(
        project_identifier=project_identifier,
        folder_id=folder_id,
        unfiled=unfiled,
        offset=(pagination.p - 1) * pagination.page_size,
        limit=pagination.page_size,
        search=search,
    )

    return SuccessResponse(data=result)


# ============ Web 子功能管理接口 ============

@router.get(
    "/sub-functions",
    response_model=SuccessResponse,
    summary="获取 Web 子功能列表",
    description="获取项目下的所有 Web 子功能列表，支持搜索和过滤",
)
async def list_web_sub_functions(
    project_identifier: str,
    service: WebFunctionServiceDep,
    pagination: PaginationDep,
    function_id: Optional[str] = Query(None, description="功能 ID 过滤"),
    folder_id: Optional[str] = Query(None, description="文件夹 ID 过滤"),
    unfiled: bool = Query(False, description="只返回未归档(根目录)的子功能"),
    search: Optional[str] = Query(None, description="搜索关键词"),
):
    """获取 Web 子功能列表"""
    result = await service.list_web_sub_functions(
        project_identifier=project_identifier,
        function_id=function_id,
        folder_id=folder_id,
        unfiled=unfiled,
        offset=(pagination.p - 1) * pagination.page_size,
        limit=pagination.page_size,
        search=search,
    )

    return SuccessResponse(data=result)


@router.post(
    "/sub-functions",
    response_model=SuccessResponse,
    summary="创建 Web 子功能",
    description="创建新的 Web 子功能定义",
)
async def create_web_sub_function(
    project_identifier: str,
    request: CreateWebSubFunctionRequest,
    service: WebFunctionServiceDep,
):
    """创建 Web 子功能"""
    result = await service.create_web_sub_function(
        project_identifier=project_identifier,
        **request.model_dump(),
    )

    return SuccessResponse(data=result, message="Web 子功能创建成功")


@router.put(
    "/sub-functions/order",
    response_model=SuccessResponse,
    summary="原子保存 Web 子功能顺序",
    description="按文件夹或功能分组保存完整顺序，不能跨项目或覆盖其他分组。",
)
async def reorder_web_sub_functions(
    project_identifier: str,
    request: WebSubFunctionOrderRequest,
    service: WebFunctionServiceDep,
):
    result = await service.reorder_web_sub_functions(
        project_identifier=project_identifier,
        items=[item.model_dump() for item in request.items],
        folder_id=request.folder_id,
        function_id=request.function_id,
    )
    return SuccessResponse(data=result, message="Web 子功能顺序保存成功")


@router.get(
    "/sub-functions/{sub_function_id}",
    response_model=SuccessResponse,
    summary="获取 Web 子功能详情",
    description="获取指定 Web 子功能的详细信息",
)
async def get_web_sub_function(
    sub_function_id: str,
    service: WebFunctionServiceDep,
):
    """获取 Web 子功能详情"""
    result = await service.get_web_sub_function(sub_function_id=sub_function_id)
    return SuccessResponse(data=result)
# noqa  Mi80OmFIVnBZMlhsa0pYb2phTTZRMHhvTnc9PTplNDAwMmJjOQ==


@router.patch(
    "/sub-functions/{sub_function_id}",
    response_model=SuccessResponse,
    summary="更新 Web 子功能",
    description="更新指定 Web 子功能的信息",
)
async def update_web_sub_function(
    sub_function_id: str,
    request: UpdateWebSubFunctionRequest,
    service: WebFunctionServiceDep,
):
    """更新 Web 子功能"""
    result = await service.update_web_sub_function(
        sub_function_id=sub_function_id,
        **request.model_dump(exclude_unset=True),
    )

    return SuccessResponse(data=result, message="Web 子功能更新成功")


@router.delete(
    "/sub-functions/{sub_function_id}",
    response_model=SuccessResponse,
    summary="删除 Web 子功能",
    description="删除指定的 Web 子功能",
)
async def delete_web_sub_function(
    project_identifier: str,
    sub_function_id: str,
    service: WebFunctionServiceDep,
    request: Optional[DeleteWebSubFunctionRequest] = None,
):
    """先盘点；仅在明确确认后备份并删除选中的场景及其专属成果。"""
    confirmation = request or DeleteWebSubFunctionRequest()
    result = await service.delete_web_sub_function(
        project_identifier=project_identifier,
        sub_function_id=sub_function_id,
        confirm=confirmation.confirm,
        expected_identifier=confirmation.expected_identifier,
    )
    return SuccessResponse(data=result)


@router.get(
    "/sub-functions/{sub_function_id}/artifacts",
    response_model=SuccessResponse,
    summary="获取 Web 子功能测试成果物",
    description="获取指定 Web 子功能的所有测试成果物（测试计划、测试用例、测试脚本、测试报告）",
)
async def get_web_sub_function_artifacts(
    sub_function_id: str,
    service: WebFunctionServiceDep,
):
    """获取 Web 子功能测试成果物"""
    result = await service.get_sub_function_artifacts(sub_function_id=sub_function_id)
    return SuccessResponse(data=result)


@router.get(
    "/{function_id}",
    response_model=SuccessResponse,
    summary="获取 Web 功能详情",
    description="获取指定 Web 功能的详细信息",
)
async def get_web_function(
    function_id: str,
    service: WebFunctionServiceDep,
):
    """获取 Web 功能详情"""
    result = await service.get_web_function(function_id=function_id)
    return SuccessResponse(data=result)


@router.patch(
    "/{function_id}",
    response_model=SuccessResponse,
    summary="更新 Web 功能",
    description="更新指定 Web 功能的信息",
)
async def update_web_function(
    function_id: str,
    request: UpdateWebFunctionRequest,
    service: WebFunctionServiceDep,
):
    """更新 Web 功能"""
    result = await service.update_web_function(
        function_id=function_id,
        **request.model_dump(exclude_unset=True),
    )

    return SuccessResponse(data=result, message="Web 功能更新成功")


@router.delete(
    "/{function_id}",
    response_model=SuccessResponse,
    summary="删除 Web 功能",
    description="删除指定的 Web 功能",
)
async def delete_web_function(
    function_id: str,
    service: WebFunctionServiceDep,
):
    """删除 Web 功能"""
    result = await service.delete_web_function(function_id=function_id)
    return SuccessResponse(data=result)
# pylint: disable  My80OmFIVnBZMlhsa0pYb2phTTZRMHhvTnc9PTplNDAwMmJjOQ==


# ============ AI 生成测试(由前端按钮触发,后端转发 LangGraph web_agent) ============


class GenerateTestsRequest(BaseModel):
    """AI 生成测试请求(同步落库版:V1 简化)

    V1 同步等结果(给用户既所见即所得)。后续的 BatchRun/进度轮询走异步模型。
    """

    prompt: Optional[str] = None
    """自定义补充说明,拼到系统 prompt 后面。"""
    web_execution_mode: Literal["headful", "headless"] = "headful"
    """场景生成默认可见探索；批量、定时及其他 Agent 不经过此入口。"""


class GenerateTestsResponse(BaseModel):
    """AI 生成测试响应"""

    sub_function_id: str
    thread_id: str
    total_test_cases_added: int
    artifact_attachment_ids: list[str]
    message: str


@router.post(
    "/sub-functions/{sub_function_id}/generate-tests",
    response_model=SuccessResponse,
    summary="AI 生成 Web 子功能测试用例",
    description=(
        "前端点'AI 生成测试'按钮 → 后端把请求转成 web_agent (LangGraph) run "
        "并同步等待落库完成。web_agent 走标准管线: get_sub_function_details → "
        "save_web_test_plan → save_web_test_cases → save_web_test_script,落库时同步 "
        "web_sub_functions.total_test_cases 为当前完整用例数,前端图标由灰时钟翻对勾。"
    ),
)
async def generate_tests_for_sub_function(
    project_identifier: str,
    sub_function_id: str,
    request: GenerateTestsRequest,
    http_request: Request,
    service: WebFunctionServiceDep,
    current_user: CurrentUserDep,
):
    """AI 生成测试用例 (同步版)。

    流程:
    1. 校 sub_function 属于本项目
    2. 取 web_agent assistant_id (LangGraph /assistants/search)
    3. 创 thread + run/wait (blocking, LANGGRAPH 同步返回)
    4. 抽出 save_web_test_cases 调用的 attachment_id + total_test_cases_added
    5. 返回给前端

    关键依赖:
    - langgraph-api 跑 :2026, graph_id="web_agent"
    - save_web_test_cases 需要 LLM 能调的 tool -- 必须 web_agent middleware
      (PluginMCPMiddleware + skills) 完整
    """
    import json
    import urllib.error
    import urllib.request
    from uuid import UUID

    from sqlalchemy import select

    from deeptutor.testlab_backend.models.web_function import WebSubFunction

    session = service.session  # type: ignore[attr-defined]
    project = await service.project_repo.get_by_identifier(project_identifier)  # type: ignore[attr-defined]
    if not project:
        return SuccessResponse(data={"error": "项目不存在"}, message="项目不存在")

    try:
        sub_uuid = UUID(sub_function_id)
    except (TypeError, ValueError):
        return SuccessResponse(data={"error": f"非法 sub_function_id: {sub_function_id}"},
                               message="参数错误")

    stmt = select(WebSubFunction).where(
        WebSubFunction.id == sub_uuid, WebSubFunction.project_id == project.id
    )
    sub_fn = (await session.execute(stmt)).scalar_one_or_none()
    if not sub_fn:
        return SuccessResponse(data={"error": "子功能不存在或不属于本项目"}, message="子功能不存在")

    # ---- Current deployment's LangGraph API ----
    from deeptutor.testlab_backend.config.settings import settings
    base = settings.langgraph_api_url
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # RBAC Phase-C: 把当前请求的 bearer/cookie token 透传到 langgraph_api。
    # - auth_disabled=True 本机免登:无 token 可拿,不着头(此时 langgraph_auth
    #   也以 default admin 放行,见 langgraph_auth.authenticate)。
    # - auth_disabled=False 生产模式:langgraph_auth 必须见 Bearer,这里从
    #   Authorization header 优先 / access_token cookie 兜底拿同一 JWT,
    #   langgraph 侧用同一 secret/audience 校验 (security.jwt.decode_access_token)。
    _forward_token: Optional[str] = None
    _auth_hdr = http_request.headers.get("Authorization")
    if _auth_hdr and _auth_hdr.lower().startswith("bearer "):
        _forward_token = _auth_hdr.split(None, 1)[1]
    if not _forward_token:
        _forward_token = http_request.cookies.get("access_token")

    def _auth_headers() -> dict[str, str]:
        h = {"Accept": "application/json"}
        if _forward_token:
            h["Authorization"] = f"Bearer {_forward_token}"
        return h

    def _post(path: str, payload: dict, timeout: int = 300) -> dict:
        headers = {"Content-Type": "application/json", **_auth_headers()}
        req = urllib.request.Request(
            f"{base}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def _get(path: str, timeout: int = 60) -> dict:
        req = urllib.request.Request(f"{base}{path}", headers=_auth_headers())
        with opener.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    # 1. 找 web_agent assistant
    try:
        assistants = _post("/assistants/search", {"limit": 50})
    except (urllib.error.URLError, ConnectionError) as e:
        return SuccessResponse(
            data={"error": f"LangGraph :2026 不可达: {e}"},
            message="LangGraph 未启动,请先跑 `python scripts/testlab_stack.py start --only 2026`",
        )
    web_agent = next((a for a in assistants if a.get("graph_id") == "web_agent"), None)
    if not web_agent:
        return SuccessResponse(data={"error": "web_agent 未注册到 LangGraph"}, message="graph 未注册")
    aid = web_agent["assistant_id"]

    # 2. 拼 prompt
    extra = f"\n用户补充: {request.prompt.strip()}" if (request.prompt and request.prompt.strip()) else ""
    prompt = (
        f"项目 {project_identifier}, Web 子功能 {sub_fn.identifier}「{sub_fn.display_name}」"
        f" (sub_function_id={sub_function_id});\n\n"
        "请先加载 orchestrator，并完成 web 测试用例生成:\n"
        "1. 调 get_sub_function_details 获取完整定义；已有脚本先读当前成果，复用可直接运行的\n"
        "   登录依赖与导航。新增案例只探索新增未知步骤，保留其他有效用例；仅执行不重探\n"
        "2. **前置条件**: 显式提取 custom_config.precondition + test_data.precondition，\n"
        "   必须在测试计划、用例 preconditions 和实际 fixture/helper 中一致落实。\n"
        "   依赖登录成功案例不允许只写文字，脚本必须 import 调用真实的共享前置实现\n"
        "3. **探索**: 仅未知步骤进入 explorer。BrowserSkill 优先；只有 daemon、扩展、连接或\n"
        "   会话创建等通道不可用时才单次切换 Playwright，不要求两类浏览器各探索一遍。\n"
        "   BrowserSkill 只操作本会话任务 tab，结束后停止该会话，不操作日常 Chrome\n"
        "4. 用 planner 生成/补充测试计划(markdown)，用 case-designer 设计一致的结构化案例\n"
        "5. 调 save_web_test_cases 落库；首次生成按需求给出足够有效案例，覆盖增量新增不限定 5 条\n"
        "6. generator 用既有 fixture/helper 与真实定位器生成 Python+Playwright+pytest+Allure\n"
        "   完整脚本；凭证由 runtime_get 读取，不把 Agent 逐步操作写成正式执行步骤\n"
        "7. 调 save_web_test_script 落库；已有脚本先读 content_version 并保留仍有效用例\n"
        "8. headful 模式必须调 run_webtest_suite(headless=False) 正式试跑;\n"
        "   headless 模式调 run_webtest_suite(headless=True),核对真实运行结果\n"
        f"{extra}\n\n"
        "完成后输出: save_web_test_cases 返回的 attachment_id + total_test_cases 数。"
    )

    # 3. 创 thread + run/wait
    # RBAC Phase-B: 把当前用户与项目塞进 RunnableConfig.configurable 与 graph context,
    # langgraph runtime 会把它解析到 ctx(WebAgentContext.user_id/project_id),
    # 供 agent 工具 user_workspace() 取目录隔离之用.
    logger.info(
        "RBAC: langgraph run with user_id=%s project_id=%s sub_function=%s",
        current_user.id, project.id, sub_function_id,
    )
    try:
        thread = _post("/threads", {"metadata": {"owner": str(current_user.id)}})
        tid = thread["thread_id"]
        run = _post(f"/threads/{tid}/runs/wait", {
            "assistant_id": aid,
            "input": {"messages": [{"role": "user", "content": prompt}]},
            "config": {"configurable": {
                "model_name": "kimi-k3",
                "user_id": str(current_user.id),
                "project_id": str(project.id),
                "web_execution_mode": request.web_execution_mode,
                "sub_function_id": str(sub_function_id),
            }},
            "context": {
                "project_identifier": project_identifier,
                "sub_function_id": str(sub_function_id),
                "current_user_id": str(current_user.id),
                "user_id": str(current_user.id),
                "project_id": str(project.id),
                "web_execution_mode": request.web_execution_mode,
            },
        }, timeout=600)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
        return SuccessResponse(data={"error": f"LangGraph run 失败: {e}"}, message="生成失败")

    # 4. 重新读 sub_function 看 total_test_cases 增量
    await session.refresh(sub_fn)
    added = sub_fn.total_test_cases or 0

    # 5. 列出 attachments 用于响应
    from deeptutor.testlab_backend.models.attachment import Attachment, AttachmentEntityType
    att_stmt = select(Attachment).where(
        Attachment.entity_id == sub_uuid,
        Attachment.entity_type.in_([
            AttachmentEntityType.WEB_TEST_PLAN,
            AttachmentEntityType.WEB_TEST_CASE,
            AttachmentEntityType.WEB_TEST_SCRIPT,
        ]),
    ).order_by(Attachment.created_at.desc()).limit(10)
    atts = (await session.execute(att_stmt)).scalars().all()

    return SuccessResponse(
        data=GenerateTestsResponse(
            sub_function_id=sub_function_id,
            thread_id=tid,
            total_test_cases_added=added,
            artifact_attachment_ids=[str(a.id) for a in atts],
            message=f"已为 {sub_fn.display_name} 生成 {added} 个测试用例",
        ).model_dump(),
        message="AI 生成完成",
    )


# ============ 批量执行 ============


class FunctionBatchRunRequest(BaseModel):
    """Web 功能批量执行请求"""

    function_ids: list[str]


from deeptutor.testlab_backend.services.test_execution_aggregation import execute_web_suites


@router.post(
    "/batch-run",
    response_model=SuccessResponse,
    summary="批量执行 Web 功能下全部测试",
    description="勾选 N 个功能 → 并发触发这些功能下所有 Web 测试;HTTP 立即返回触发的测试列表",
)
async def batch_run_web_functions(
    project_identifier: str,
    payload: FunctionBatchRunRequest,
    service: WebFunctionServiceDep,
):
    """一次选择登记一个公开父运行；无脚本保留为子级跳过明细。"""
    from uuid import UUID

    from sqlalchemy import select

    from deeptutor.testlab_backend.models.web_function import WebFunction
    from deeptutor.testlab_backend.models.web_test import WebTest

    if not payload.function_ids:
        return SuccessResponse(
            data={"functions": [], "total_tests": 0, "triggered": 0, "items": []},
            message="未提供功能 ID",
        )

    function_uuids: list[UUID] = []
    for fid in payload.function_ids:
        try:
            function_uuids.append(UUID(fid))
        except (TypeError, ValueError):
            return SuccessResponse(data={"error": f"非法 function_id: {fid}"}, message="参数错误")

    # 用service 的 session 拿出归属本项目的功能与测试
    session = service.session  # type: ignore[attr-defined]
    # 项目 resolution:与 WebTestService 一致,通过 project_repo 获取
    project = await service.project_repo.get_by_identifier(project_identifier)  # type: ignore[attr-defined]
    if not project:
        return SuccessResponse(data={"error": "项目不存在"}, message="项目不存在")

    fn_stmt = select(WebFunction).where(
        WebFunction.id.in_(function_uuids), WebFunction.project_id == project.id
    )
    fn_rows = (await session.execute(fn_stmt)).scalars().all()
    if not fn_rows:
        return SuccessResponse(data={"error": "功能不存在或不属于本项目"}, message="功能不存在")

    fn_ids = [f.id for f in fn_rows]
    test_stmt = select(WebTest).where(
        WebTest.project_id == project.id, WebTest.function_id.in_(fn_ids)
    )
    tests = (await session.execute(test_stmt)).scalars().all()

    runnable_ids: list[str] = []
    items: list[dict] = []
    triggered = 0
    skipped_no_script = 0
    for t in tests:
        if not t.script_path:
            skipped_no_script += 1
            items.append(
                {
                    "web_test_id": str(t.id),
                    "name": t.name,
                    "function_id": str(t.function_id) if t.function_id else None,
                    "status": "skipped",
                    "reason": "no_script",
                }
            )
            continue
        runnable_ids.append(str(t.id))
        triggered += 1
        items.append(
            {
                "web_test_id": str(t.id),
                "name": t.name,
                "function_id": str(t.function_id) if t.function_id else None,
                "status": "queued",
            }
        )

    parent = await execute_web_suites(session, project, list(tests)) if tests else None

    return SuccessResponse(
        data={
            **(parent or {}),
            "functions": [{"id": str(f.id), "name": f.display_name or f.name} for f in fn_rows],
            "total_tests": len(tests),
            "triggered": triggered,
            "skipped_no_script": skipped_no_script,
            "items": items,
        },
        message=f"已触发 {triggered} 条 Web 测试",
    )

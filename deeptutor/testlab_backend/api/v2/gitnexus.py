"""全栈分析(gitnexus)本地服务托管路由

- GET  /gitnexus/status   当前状态(running/installing/starting/stopped/error)
- POST /gitnexus/ensure   幂等确保:未运行则全局安装(首次)+后台拉起 gitnexus serve
"""

from fastapi import APIRouter

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep
from deeptutor.testlab_backend.services import gitnexus_service

router = APIRouter()


@router.get("/gitnexus/status")
async def gitnexus_status(_: CurrentUserIdDep):
    return await gitnexus_service.get_status()


@router.post("/gitnexus/ensure")
async def gitnexus_ensure(_: CurrentUserIdDep):
    return await gitnexus_service.ensure()

"""
LangGraph 自定义鉴权:基于 metadata.owner 的用户级隔离.

落地设计:
- 鉴权复用 `deeptutor.testlab_backend.security.jwt.decode_access_token`
- 写操作(threads/assistants/crons create)强制 metadata.owner = ctx.user.identity
- 读/改/删校验 value.metadata.owner 与当前用户一致(owner 为 None 视作系统资源,放行)
- search 强制注入 owner 过滤 + 同时返回 FilterType 给 DB 层
- store namespace 首段必须等于 identity,否则 403

启用方式:在 langgraph.json (或 LANGGRAPH_AUTH env) 配置
    {"auth": {"path": "deeptutor.testlab_backend.langgraph_auth:auth"}}

客户端调 langgraph 必须持有自己的 JWT,由后端透传 Authorization 头(详见 §6 全链路传递).
"""
from __future__ import annotations

import logging

from langgraph_sdk import Auth

from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.security.jwt import decode_access_token

logger = logging.getLogger(__name__)

auth = Auth()


# ===================================================================== 认证

@auth.authenticate
async def authenticate(authorization: str | None) -> Auth.types.MinimalUserDict:
    """从 Authorization: Bearer <jwt> 解析用户身份.

    失败抛 401. 成功返回 MinimalUserDict:
        identity:        str(user.uuid) —— 后续所有 owner 字段值
        display_name:    邮箱或 identity 兜底
        is_authenticated / permissions: langgraph_sdk 期望的键

    兼容分支(auth_disabled=True):
        与 testlab_backend.api.deps.get_current_user 逻辑保持一致 —— 本机免登
        场景后端不签发/校验 JWT,直接视为 settings.default_user_id 管理员。
        这里同样跳过 bearer 校验,identity 固定为 default admin。
        生产必须 AUTH_DISABLED=False,届时下方 JWT 校验生效。
    """
    if settings.auth_disabled:
        return {
            "identity": settings.default_user_id,
            "is_authenticated": True,
            "display_name": settings.default_user_email,
            "permissions": [],
        }

    if not authorization or not authorization.lower().startswith("bearer "):
        raise Auth.exceptions.HTTPException(401, "missing bearer")

    token = authorization.split(None, 1)[1]
    try:
        # 复用现有 JWT 解码;jwt.decode_access_token 内部 raise fastapi.HTTPException,这里
        # 重新抛出 langgraph_sdk 的 HTTPException 让 langgraph runtime 识别.
        payload = decode_access_token(token)
    except Exception as exc:  # noqa: BLE001
        raise Auth.exceptions.HTTPException(401, f"invalid bearer: {exc}") from exc

    identity = payload["sub"]
    return {
        "identity": identity,
        "is_authenticated": True,
        "display_name": payload.get("email", identity),
        "permissions": [],  # v1 未启用细粒度权限位,仅靠 metadata.owner 隔离
    }


# ===================================================================== 写:强制 owner

@auth.on.threads.create
@auth.on.assistants.create
@auth.on.crons.create
async def add_owner(ctx: Auth.types.AuthContext, value: dict) -> None:
    """create 时强制把 metadata.owner 写为当前用户.

    即便客户端伪造 metadata,也以服务端认定身份为准(详见 Flowise CVE 教训).
    """
    md = value.setdefault("metadata", {})
    md["owner"] = ctx.user.identity
    logger.debug("RBAC langgraph create owner=%s resource_keys=%s", ctx.user.identity, list(value.keys()))


# ===================================================================== 读/改/删:owner 校验

@auth.on.threads.read
@auth.on.threads.update
@auth.on.threads.delete
@auth.on.assistants.read
@auth.on.assistants.update
@auth.on.assistants.delete
@auth.on.crons.read
@auth.on.crons.update
@auth.on.crons.delete
async def owner_guard(ctx: Auth.types.AuthContext, value: dict) -> None:
    """读/改/删校验 metadata.owner.

    owner 为 None 视为系统共享资源 / 历史数据(23G admin 落地前),放行.
    """
    owner = (value.get("metadata") or {}).get("owner")
    if owner and owner != ctx.user.identity:
        raise Auth.exceptions.HTTPException(403, "not your resource")


# ===================================================================== search:注入 owner filter

@auth.on.threads.search
@auth.on.assistants.search
@auth.on.crons.search
async def inject_owner_filter(ctx: Auth.types.AuthContext, value: dict) -> Auth.types.FilterType:
    """search 强制把 metadata.owner 设为当前用户,并将其作为 filter 传给 DB 层.

    - 客户端即使传了其他 owner,也被 server 端覆盖
    - 返回 FilterType 让 langgraph runtime 在 DB 层按 metadata->>'owner' 过滤
    """
    md = value.setdefault("metadata", {})
    md["owner"] = ctx.user.identity
    return {"owner": ctx.user.identity}


# ===================================================================== store:namespace 校验

@auth.on.store()
async def store_guard(ctx: Auth.types.AuthContext, value: dict) -> None:
    """store 操作的 namespace 必须以 identity 为首段.

    设计文档 §5.3:store 按 (user_id, ...) 隔离.
    空 namespace(langgraph 内部场景,例如 GraphSchema)直接放行;有 ns 时强制校验.
    """
    namespace = value.get("namespace") or ()
    if not namespace:
        return
    first = namespace[0] if isinstance(namespace, (list, tuple)) else namespace
    if first != ctx.user.identity:
        raise Auth.exceptions.HTTPException(403, "not your store namespace")

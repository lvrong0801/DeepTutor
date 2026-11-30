"""Grafana 大屏接入路由

- GET  /grafana/status          探测 Grafana 是否在线 + 是否已登录
- POST /grafana/login           提交 base/user/pass 到 Grafana 验证凭据;成功后写 CONFIG_STORE
- POST /grafana/logout          清理 SESSION_STORE,Cookie 清理保留兼容
- GET  /grafana/config          列出运行期保存的 active + 各 base 配置(不含密码)
- POST /grafana/config          保存一条配置(可选 make_active=True 切换)
- DELETE /grafana/config        删除一条配置

打开 dashboard 的策略(用户偏好 2026-11-06):
  已彻底放弃 iframe + /grafana-proxy 反向代理。前端直接在浏览器新窗口打开
  `${grafana_base}/d/<uid>?kiosk&from=...&to=...` 原生 Grafana 页面,
  cookie 走浏览器原生路径,首次需用户在该站点登录一次,后续跳转丝滑。
"""
from __future__ import annotations

import httpx
import structlog
from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field

from deeptutor.testlab_backend.api.deps import CurrentUserIdDep
from deeptutor.testlab_backend.services.grafana_service import (
    CONFIG_STORE,
    GRAFANA_BASE_DEFAULT,
    SESSION_STORE,
    GrafanaCredential,
    login_to_grafana,
)

logger = structlog.stdlib.get_logger(__name__)

router = APIRouter()


# ============ models ============

class GrafanaLoginRequest(BaseModel):
    base_url: str = Field(..., description="Grafana base url,如 http://10.99.134.3:3000")
    username: str = Field(...)
    password: str = Field(...)


class GrafanaStatusResponse(BaseModel):
    ok: bool
    base: str
    online: bool
    version: str | None = None
    authenticated: bool = False
    username: str | None = None
    message: str | None = None


# ============ status ============

@router.get("/grafana/status", response_model=GrafanaStatusResponse)
async def grafana_status(_: CurrentUserIdDep, base: str | None = None):
    """探测 Grafana 是否在线以及当前是否已认证"""
    cred = GrafanaCredential(base=base) if base else GrafanaCredential.resolve()
    base_url = cred.base or GRAFANA_BASE_DEFAULT

    # online check
    try:
        async with httpx.AsyncClient(timeout=5.0, follow_redirects=False, trust_env=False) as client:
            resp = await client.get(f"{base_url}/api/health")
            online = resp.status_code in (200, 401, 403)
            version = None
            if resp.status_code == 200:
                try:
                    d = resp.json()
                    version = d.get("version")
                except Exception:
                    pass
    except httpx.RequestError as e:
        return GrafanaStatusResponse(
            ok=False, base=base_url, online=False,
            message=f"网络不通: {type(e).__name__}",
        )

    # authed check: 看有没有 session_store 里的凭据
    stored = SESSION_STORE.get(base_url)
    if stored:
        return GrafanaStatusResponse(
            ok=True, base=base_url, online=True, version=version,
            authenticated=True, username=stored.get("user"),
        )

    # 没有则尝试 base auth(user/pass 已从 env/file 拿)
    if cred.user and cred.passwd:
        return GrafanaStatusResponse(
            ok=True, base=base_url, online=True, version=version,
            authenticated=True, username=cred.user,
            message="来自环境变量/凭据文件",
        )

    return GrafanaStatusResponse(
        ok=True, base=base_url, online=online, version=version,
        authenticated=False, message="未登录;iframe 可能跳到 Grafana 登录页",
    )


# ============ login ============

@router.post("/grafana/login")
async def grafana_login(_: CurrentUserIdDep, body: GrafanaLoginRequest, response: Response):
    """代理登录 Grafana,把 session cookie 写到 127.0.0.1:8200 域下;同时把凭据写进 CONFIG_STORE 作为 active config"""
    ok, msg, cookies = await login_to_grafana(body.base_url, body.username, body.password)
    if not ok:
        status_code = (
            status.HTTP_401_UNAUTHORIZED if "用户名" in msg or "密码" in msg else
            status.HTTP_502_BAD_GATEWAY if "网络" in msg else status.HTTP_500_INTERNAL_SERVER_ERROR
        )
        raise HTTPException(status_code=status_code, detail=msg)

    # 写到 CONFIG_STORE: 这条 base 成为 active,后续 proxy/透明续登录都用它
    base_norm = body.base_url.rstrip("/")
    CONFIG_STORE.set_cred(base_norm, user=body.username, passwd=body.password)
    CONFIG_STORE.set_active(base_norm)

    # 写 cookie 到 127.0.0.1:8200 域下,这样 iframe 加载 /grafana-proxy/... 时浏览器会带
    for name, value in cookies.items():
        if not name.startswith("grafana_"):
            continue
        response.set_cookie(
            key=name,
            value=value,
            path="/",
            httponly=True,
            samesite="lax",   # 同站(127.0.0.1:8200 内) 都可,无需 none+secure
            # 不设 secure,因为是 http://
            # 不设 max_age,会话 cookie 跟着浏览器走
        )
    return {
        "ok": True,
        "message": msg,
        "base_url": body.base_url,
        "username": body.username,
        "cookies_set": [n for n in cookies if n.startswith("grafana_")],
    }


@router.post("/grafana/logout")
async def grafana_logout(_: CurrentUserIdDep, response: Response, base_url: str | None = None):
    """清理 session_store 和 cookie;若给了 base_url,顺带把 CONFIG_STORE 里那条也清掉(但保留 active 指向)"""
    cred = GrafanaCredential.resolve()
    target = (base_url or cred.base or "").rstrip("/")
    if target:
        SESSION_STORE.clear(target)
    else:
        SESSION_STORE.clear()
    for name in ("grafana_session", "grafana_session_expiry", "grafana_rember", "redirect_to"):
        response.delete_cookie(key=name, path="/")
    return {"ok": True, "cleared": target or None}


# ============ config 管理(内存) ============

class GrafanaConfigPutRequest(BaseModel):
    base_url: str = Field(..., description="Grafana base url")
    username: str = Field("")
    password: str = Field("")
    token: str = Field("", description="可选,有 token 优先于 user/pass")
    make_active: bool = Field(True, description="保存后是否设为当前 active")


class GrafanaConfigItem(BaseModel):
    base: str
    user: str
    is_active: bool = False
    login_at: float = 0.0


class GrafanaConfigResponse(BaseModel):
    ok: bool
    active_base: str = ""
    items: list[GrafanaConfigItem]


@router.get("/grafana/config", response_model=GrafanaConfigResponse)
async def grafana_config_get(_: CurrentUserIdDep):
    """列出运行期保存的配置(不含密码)"""
    active = CONFIG_STORE.get_active()
    items = []
    for it in CONFIG_STORE.list_bases():
        items.append(GrafanaConfigItem(
            base=it["base"],
            user=it.get("user", ""),
            is_active=bool(active and it["base"] == active["base"]),
            login_at=it.get("login_at", 0),
        ))
    return GrafanaConfigResponse(
        ok=True,
        active_base=active["base"] if active else "",
        items=items,
    )


@router.post("/grafana/config", response_model=GrafanaConfigResponse)
async def grafana_config_put(_: CurrentUserIdDep, body: GrafanaConfigPutRequest):
    """保存一条配置(不写明文到磁盘);make_active 时切换 active"""
    base_norm = body.base_url.rstrip("/")
    if not base_norm:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "base_url 不能为空")
    CONFIG_STORE.set_cred(base_norm, user=body.username, passwd=body.password, token=body.token)
    if body.make_active:
        CONFIG_STORE.set_active(base_norm)
    return await grafana_config_get(_)


@router.delete("/grafana/config", response_model=GrafanaConfigResponse)
async def grafana_config_delete(_: CurrentUserIdDep, base_url: str):
    """删除一条配置;若它是 active 则清空 active"""
    CONFIG_STORE.remove(base_url)
    SESSION_STORE.clear(base_url)
    return await grafana_config_get(_)



__all__ = ["router"]

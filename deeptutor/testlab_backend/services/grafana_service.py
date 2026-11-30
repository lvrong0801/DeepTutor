"""Grafana 反向代理服务

为什么需要它:
  Grafana 服务端 anonymous 关闭时,iframe 嵌入必须先登录拿到 grafana_session cookie。
  但 DeepTutor 跑 127.0.0.1,Grafana 跑 10.99.134.3,两个 host 不同源——
  Cookie Domain 无法跨 host 设置(W3C 规范),所以纯"后端帮登录然后写 cookie"方案
  走不通。

  唯一干净的解法: 由 DeepTutor 后端反向代理 Grafana,iframe 直接指向代理 URL
  (http://127.0.0.1:8200/grafana-proxy/...),所有 cookie 都落在 127.0.0.1 域下,
  登录后立即生效,无需用户手动打开 Grafana 页面。

凭据来源(优先级从高到低):
  1. CONFIG_STORE(active_base,运行期通过 POST /grafana/login 或 /grafana/config 写入,不落盘)
  2. 环境变量 GRAFANA_BASE / GRAFANA_USER / GRAFANA_PASS / GRAFANA_TOKEN
  3. backend/workspace/perftest/monitor/.grafana_cred.json
  4. POST /api/v2/grafana/login 提交 (同时写入 SESSION_STORE + CONFIG_STORE)

凭据只在后端进程内,不写明文到 web/客户端/日志。
"""
from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any, Optional

import httpx
import structlog

logger = structlog.stdlib.get_logger(__name__)

_CRED_FILE = (
    Path(__file__).resolve().parents[3]  # deeptutor/testlab_backend/services → repo root
    / "backend" / "workspace" / "perftest" / "monitor" / ".grafana_cred.json"
)


class GrafanaCredential:
    """从环境变量或 cred 文件读取的 Grafana 凭据"""

    def __init__(self, base: str, user: str = "", passwd: str = "", token: str = ""):
        self.base = base.rstrip("/")
        self.user = user
        self.passwd = passwd
        self.token = token

    @classmethod
    def from_env(cls) -> Optional["GrafanaCredential"]:
        base = os.environ.get("GRAFANA_BASE", "").rstrip("/")
        if not base:
            return None
        return cls(
            base=base,
            user=os.environ.get("GRAFANA_USER", "").strip(),
            passwd=os.environ.get("GRAFANA_PASS", ""),
            token=os.environ.get("GRAFANA_TOKEN", "").strip(),
        )

    @classmethod
    def from_file(cls) -> Optional["GrafanaCredential"]:
        if not _CRED_FILE.exists():
            return None
        try:
            d = json.loads(_CRED_FILE.read_text(encoding="utf-8"))
        except Exception:
            return None
        base = d.get("base", "").rstrip("/")
        if not base:
            return None
        return cls(
            base=base,
            user=d.get("user", "").strip(),
            passwd=d.get("pass", ""),
            token=d.get("token", "").strip(),
        )

    @classmethod
    def from_config_store(cls) -> Optional["GrafanaCredential"]:
        """从 CONFIG_STORE 拿 active_base 那条。若 active_base 指向的 base 在 bases 里没凭据,退 None。"""
        meta = CONFIG_STORE.get_active()
        if not meta:
            return None
        base = meta.get("base", "")
        cred_map = CONFIG_STORE.get_cred(base)
        if not cred_map:
            return None
        return cls(
            base=base,
            user=cred_map.get("user", ""),
            passwd=cred_map.get("pass", ""),
            token=cred_map.get("token", ""),
        )

    @classmethod
    def resolve(cls) -> "GrafanaCredential":
        """config_store > env > file;都没有时返回空 base 的占位,让调用方报错"""
        return cls.from_config_store() or cls.from_env() or cls.from_file() or cls(base="")


class GrafanaSessionStore:
    """运行期 user+passwd 存内存,不落盘。restart 清空。"""

    def __init__(self) -> None:
        self._by_key: dict[str, dict[str, Any]] = {}  # base → {"user","pass","login_at"}

    def set(self, base: str, user: str, passwd: str) -> None:
        self._by_key[base.rstrip("/")] = {
            "user": user,
            "pass": passwd,
            "login_at": time.time(),
        }

    def get(self, base: str) -> Optional[dict[str, Any]]:
        return self._by_key.get(base.rstrip("/"))

    def clear(self, base: str | None = None) -> None:
        if base is None:
            self._by_key.clear()
        else:
            self._by_key.pop(base.rstrip("/"), None)


# 全局单例
SESSION_STORE = GrafanaSessionStore()


class GrafanaConfigStore:
    """运行期配置存内存,不落盘;restart 清空。

    结构:
      active_base: str  # 当前使用的 Grafana base URL
      bases: {base: {"user","pass","token","login_at"}}
    """

    def __init__(self) -> None:
        self._cfg: dict[str, Any] = {"active_base": "", "bases": {}}

    def set_active(self, base: str) -> None:
        self._cfg["active_base"] = base.rstrip("/")
        # 若该 base 还没凭据占位也允许 active —— 等 login 时会写
        self._cfg["bases"].setdefault(base.rstrip("/"), {})

    def set_cred(self, base: str, user: str = "", passwd: str = "", token: str = "") -> None:
        self._cfg["bases"][base.rstrip("/")] = {
            "user": user,
            "pass": passwd,
            "token": token,
            "login_at": time.time(),
        }

    def get_active(self) -> Optional[dict[str, str]]:
        ab = self._cfg.get("active_base", "")
        return {"base": ab} if ab else None

    def get_cred(self, base: str) -> Optional[dict[str, Any]]:
        return self._cfg["bases"].get(base.rstrip("/"))

    def list_bases(self) -> list[dict[str, Any]]:
        """返回不含密码的摘要列表给前端"""
        return [
            {"base": b, "user": v.get("user", ""), "login_at": v.get("login_at", 0)}
            for b, v in self._cfg["bases"].items()
        ]

    def remove(self, base: str) -> None:
        b = base.rstrip("/")
        self._cfg["bases"].pop(b, None)
        if self._cfg.get("active_base") == b:
            self._cfg["active_base"] = ""

    def clear(self) -> None:
        self._cfg = {"active_base": "", "bases": {}}


CONFIG_STORE = GrafanaConfigStore()


def _make_client(cred: GrafanaCredential) -> httpx.AsyncClient:
    """按凭据返回配置好的 AsyncClient(base_url=Grafana)"""
    headers: dict[str, str] = {}
    auth = None
    if cred.token:
        headers["Authorization"] = f"Bearer {cred.token}"
    elif cred.user and cred.passwd:
        auth = httpx.BasicAuth(cred.user, cred.passwd)
    # 覆盖物: referer/origin 让它看上去来自 Grafana 自身
    headers.setdefault("User-Agent", "DeepTutor-Grafana-Proxy/1.0")
    return httpx.AsyncClient(
        base_url=cred.base,
        headers=headers,
        auth=auth,
        timeout=httpx.Timeout(30.0, connect=5.0),
        follow_redirects=False,  # 由后端处理 Location 重写,否则可能跳出代理
        trust_env=False,  # **必须**: 沙箱环境里 HTTP_PROXY 指向 127.0.0.1:65149 不可用,会导致内网 Grafana 502
    )


def _basic_auth_header(user: str, passwd: str) -> str:
    return base64.b64encode(f"{user}:{passwd}".encode()).decode()


async def login_to_grafana(base: str, user: str, passwd: str) -> tuple[bool, str, dict[str, str]]:
    """代理调用 Grafana 的 /login,返回 (ok, message, cookies_dict)。

    成功后 cookies_dict 内含 grafana_session 等,交给调用方写到响应 Set-Cookie。
    """
    cred_tmp = GrafanaCredential(base=base, user=user, passwd=passwd)
    try:
        async with _make_client(cred_tmp) as client:
            # Grafana 的 /login 接受 form-encoded 的 user=...&password=...
            # 也接受 JSON {"user":..., "password":...}; 两种都试
            resp = await client.post(
                "/login",
                json={"user": user, "password": passwd},
                headers={"Content-Type": "application/json"},
            )
            if resp.status_code == 200:
                # 收集 set-cookie 里的 grafana_session / grafana_session_expiry
                cookies: dict[str, str] = {}
                for sc in resp.headers.get_list("set-cookie"):
                    # 简单解析: name=value; Path=/; HttpOnly; ...
                    first = sc.split(";", 1)[0]
                    name, _, value = first.partition("=")
                    if name and value:
                        cookies[name.strip()] = value.strip()
                if "grafana_session" in cookies or any("grafana" in n.lower() for n in cookies):
                    # 写进 session_store,持久化 base+user 让下次预填
                    SESSION_STORE.set(base, user, passwd)
                    logger.info("grafana login ok", base=base, user=user)
                    return True, "login ok", cookies
                return False, "no grafana_session cookie returned", {}
            elif resp.status_code == 401:
                return False, "用户名或密码错误", {}
            elif resp.status_code == 400:
                return False, "请求格式错误(bad login data)", {}
            else:
                return False, f"Grafana 返回 {resp.status_code}: {resp.text[:200]}", {}
    except httpx.RequestError as e:
        return False, f"网络错误: {type(e).__name__} {e}", {}
    except Exception as e:  # noqa: BLE001
        logger.error("grafana login failed", exc_info=e)
        return False, f"内部错误: {type(e).__name__}", {}


async def check_status(cred: GrafanaCredential) -> dict[str, Any]:
    """探测 Grafana /api/health,返回 {"ok": true, "version": ..., ...}"""
    if not cred.base:
        return {"ok": False, "error": "grafana base not configured"}
    try:
        async with _make_client(cred) as client:
            resp = await client.get("/api/health")
            return {"ok": resp.status_code == 200, "status_code": resp.status_code, "data": resp.json() if resp.status_code == 200 else None}
    except httpx.RequestError as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


__all__ = [
    "GrafanaCredential",
    "GrafanaSessionStore",
    "GrafanaConfigStore",
    "SESSION_STORE",
    "CONFIG_STORE",
    "login_to_grafana",
    "check_status",
    "GRAFANA_BASE_DEFAULT",
]

GRAFANA_BASE_DEFAULT = "http://10.99.134.3:3000"

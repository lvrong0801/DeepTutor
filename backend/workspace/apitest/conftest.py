# -*- coding: utf-8 -*-
"""
pytest 全局 fixture 与导入路径初始化。

说明：此 conftest 会把框架根目录加入 sys.path，
保证无论从哪个目录运行 pytest，`from config.settings import ...` / `from utils...` 都能正常导入。
"""
import sys
from pathlib import Path

import pytest

FRAMEWORK_ROOT = Path(__file__).resolve().parent
if str(FRAMEWORK_ROOT) not in sys.path:
    sys.path.insert(0, str(FRAMEWORK_ROOT))

from config.settings import (  # noqa: E402
    BASE_URL,
    LOGIN_CONFIG,
    LOGIN_PATH,
    LOGOUT_METHOD,
    LOGOUT_PATH,
    TOKEN_HEADER_KEY,
    TOKEN_PREFIX,
)
from utils.http_client import HttpClient  # noqa: E402
from utils.logger import logger  # noqa: E402


@pytest.fixture(scope="session")
def http_client():
    """全局 HTTP 客户端（session 级，复用连接，会话结束自动关闭）。"""
    logger.info("[全局 HTTP 客户端] 初始化")
    client = HttpClient(BASE_URL)
    yield client
    client.close()
    logger.info("[全局 HTTP 客户端] 会话结束")


@pytest.fixture(scope="session")
def login_token(http_client):
    """全局登录 Token（session 级）。

    通过环境变量配置登录：
    - APITEST_LOGIN_PATH: 登录接口路径，为空则跳过全局登录（返回空串）
    - APITEST_USERNAME / APITEST_PASSWORD: 登录账号
    - APITEST_LOGOUT_PATH: 登出接口路径，配置后会话结束自动登出，释放被测系统账号会话
    token 提取路径按项目实际返回结构调整（默认 data.token）。
    """
    if not LOGIN_PATH:
        logger.warning("[登录] 未配置 APITEST_LOGIN_PATH，跳过全局登录")
        yield ""
        return
    logger.info("[登录] 开始获取全局 token")
    resp = http_client.send("POST", LOGIN_PATH, json=LOGIN_CONFIG)
    assert resp.status_code == 200, f"登录失败，HTTP 状态码 {resp.status_code}：{resp.text}"
    data = resp.json()
    token = data.get("data", {}).get("token")
    assert token, f"登录响应中未提取到 token：{data}"
    full_token = f"{TOKEN_PREFIX}{token}"
    logger.info(f"[登录] 成功，token 前缀：{full_token[:20]}...")
    yield full_token
    # 会话 teardown：配置了登出路径则主动调用，让服务端 token 立即失效
    if LOGOUT_PATH:
        try:
            logout_resp = http_client.send(
                LOGOUT_METHOD,
                LOGOUT_PATH,
                headers={TOKEN_HEADER_KEY: full_token},
            )
            logger.info(f"[登出] 已调用登出接口，HTTP {logout_resp.status_code}")
        except Exception as e:  # noqa: BLE001 —— 登出失败不阻塞测试收尾
            logger.warning(f"[登出] 失败（不影响测试结果）：{e}")


@pytest.fixture(scope="session")
def auth_headers(login_token):
    """需要登录态的请求头（session 级），可直接传给 http_client.send(headers=auth_headers)。"""
    if not login_token:
        return {}
    return {TOKEN_HEADER_KEY: login_token}

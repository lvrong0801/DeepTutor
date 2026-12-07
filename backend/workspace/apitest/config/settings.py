# -*- coding: utf-8 -*-
"""
全局配置。

- 多环境切换：环境变量 APITEST_ENV，可选 dev / test / prod，默认 dev。
- 接口地址解析顺序(见 utils/data_loader.resolve_base_url):
  APITEST_BASE_URL(平台注入,最高优先) → APITEST_ENV_DATASET 指定平台数据集的 url 字段 → ENV_CONFIG。
- 测试数据(账号/密码等)用 utils.data_loader.load_platform_dataset 读平台「数据集」页,
  禁止在脚本里硬编码。
"""
import os

from utils.data_loader import resolve_base_url

# 当前环境：读取环境变量 APITEST_ENV，默认 dev
ENV = os.getenv("APITEST_ENV", "dev")

ENV_CONFIG = {
    "dev": {
        "api_base_url": "http://localhost:9621",
    },
    "test": {
        "api_base_url": "http://test.example.com",
    },
    "prod": {
        "api_base_url": "https://api.example.com",
    },
}

_current = ENV_CONFIG.get(ENV, ENV_CONFIG["dev"])
BASE_URL = resolve_base_url(_current["api_base_url"])

# 请求默认超时时间（秒）
DEFAULT_TIMEOUT = int(os.getenv("APITEST_TIMEOUT", "10"))

# ---- Token 相关配置 ----
# 登录后携带 token 的请求头字段名，常见取值："Authorization" / "token" / "X-Token"，按项目实际调整
TOKEN_HEADER_KEY = os.getenv("APITEST_TOKEN_HEADER", "Authorization")
# token 前缀（例如 "Bearer "），不需要则留空
TOKEN_PREFIX = os.getenv("APITEST_TOKEN_PREFIX", "")

# 登录接口路径，为空表示不做全局登录（conftest 的 login_token 会跳过）
LOGIN_PATH = os.getenv("APITEST_LOGIN_PATH", "")
# 默认登录账号（供 conftest 的 login_token fixture 使用）
LOGIN_CONFIG = {
    "username": os.getenv("APITEST_USERNAME", ""),
    "password": os.getenv("APITEST_PASSWORD", ""),
}
# 登出接口路径：配置后，测试会话结束会自动调用登出，避免被测系统账号 token 长期存活占用
LOGOUT_PATH = os.getenv("APITEST_LOGOUT_PATH", "")
# 登出请求方法，常见 POST（部分系统为 GET/DELETE），按项目实际调整
LOGOUT_METHOD = os.getenv("APITEST_LOGOUT_METHOD", "POST")

# ---- 业务码相关配置 ----
# 响应 JSON 中表示业务结果的字段名，以及"成功"的取值。
# 很多项目用 code=="200" 或 code==0 或 success==True，按实际调整。
BIZ_CODE_FIELD = os.getenv("APITEST_BIZ_CODE_FIELD", "code")
BIZ_SUCCESS_VALUE = os.getenv("APITEST_BIZ_SUCCESS_VALUE", "200")

# ----（可选）AI 断言配置 ----
# 使用 OpenAI 兼容接口，仅在使用 utils.ai_assert.ai_assert 时才需要，不配置不影响框架运行。
AI_ASSERT_CONFIG = {
    "api_key": os.getenv("AI_API_KEY", ""),
    "base_url": os.getenv("AI_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
    "model": os.getenv("AI_MODEL", "qwen-turbo"),
}

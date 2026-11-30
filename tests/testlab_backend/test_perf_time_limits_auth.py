"""多日测量和七天登录回归；不发模型/业务请求，不使用真实账户。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from pathlib import Path
from uuid import UUID

from fastapi import Response
from jose import jwt
import pytest
from sqlalchemy import BigInteger

from deeptutor.testlab_backend.api.v2 import auth as auth_routes
from deeptutor.testlab_backend.config.settings import settings
from deeptutor.testlab_backend.models.perf_test import PerfRun
from deeptutor.testlab_backend.security.jwt import create_access_token, decode_access_token
from deeptutor.testlab_backend.services import perf_capacity, perf_runner

WEEK_SECONDS = 7 * 86400


def _scene_config(duration=WEEK_SECONDS):
    return {"base_url": "http://model.invalid/v1", "model": "Mock-Only", "api_key": "offline-only",
            "prompt": "offline validation only", "duration_seconds": duration}


def test_multi_day_and_multi_tier_configs_are_accepted_without_network():
    result = perf_runner.normalize_config("llm", _scene_config())
    assert result["duration_seconds"] == WEEK_SECONDS
    sweep = perf_runner.normalize_config("llm", _scene_config() | {"concurrency": [1, 2]})
    assert sweep["sweep_tiers"] == [1, 2] and sweep["duration_seconds"] == WEEK_SECONDS

    capacity = perf_capacity.default_config()
    capacity.update(model="Mock-Only", base_url="http://model.invalid/v1", expected_hostname="mock-host")
    capacity["scan"]["measure_s"] = WEEK_SECONDS
    source = perf_capacity.source_config(capacity, "PS-999", "PFR-999")
    assert source["scan"]["measure_s"] == WEEK_SECONDS
    assert "concurrency" not in perf_capacity.normalize(capacity)  # 自治扫描不进入旧单档/总墙钟口径。


@pytest.mark.asyncio
async def test_evalscope_zero_wall_argument_is_not_a_kill_timeout(monkeypatch):
    proc = SimpleNamespace(poll=lambda: 0)
    monkeypatch.setattr(perf_runner.subprocess, "Popen", lambda *_args, **_kwargs: proc)
    monkeypatch.setattr(perf_runner, "_pump_subprocess", lambda *_args: ({"error": "synthetic closed"}, 0))
    import asyncio
    live = SimpleNamespace(tail_lines=[], cancel_event=asyncio.Event(), proc=None)
    _metrics, error = await perf_runner._evalscope_collect("offline-run", live, "offline.py", 0)
    assert error == "evalscope 执行失败: synthetic closed"
    assert "超时(0s)" not in (error or "")
    # 失败来自明确的假执行结果，不是 asyncio.wait_for 的总墙钟。


def test_duration_column_is_64_bit_for_multi_tier_long_runs():
    assert isinstance(PerfRun.__table__.c.duration_ms.type, BigInteger)
    assert 10 * WEEK_SECONDS * 1000 > 2**31 - 1


def test_new_testlab_jwt_and_both_cookie_routes_are_seven_days():
    token = create_access_token(UUID("00000000-0036-0000-8045-000000000001"), "offline@example.invalid")
    decoded = decode_access_token(token)
    delta = decoded["exp"] - decoded["iat"]
    assert delta == WEEK_SECONDS
    assert settings.access_token_expire_minutes == 10080

    user = SimpleNamespace(id=decoded["sub"], email=decoded["email"], username="offline",
                           is_active=True, role="admin")
    class Users:
        async def authenticate(self, _email, _password): return user
    for route in (auth_routes.login, auth_routes.refresh_token):
        response = Response()
        class Body: email = "offline@example.invalid"; password = "not-a-real-password"
        if route is auth_routes.login:
            import asyncio
            asyncio.run(route(Body(), response, Users()))
        else:
            import asyncio
            asyncio.run(route(response, user))
        cookie = response.headers["set-cookie"]
        assert "Max-Age=604800" in cookie
        assert "HttpOnly" in cookie and "Path=/" in cookie


def test_main_auth_configuration_preserves_seven_day_lifetime():
    from deeptutor.services.config import load_auth_settings
    from deeptutor.services.config.runtime_settings import DEFAULT_AUTH_SETTINGS
    assert DEFAULT_AUTH_SETTINGS["token_expire_hours"] == 168
    assert load_auth_settings()["token_expire_hours"] == 7 * 24

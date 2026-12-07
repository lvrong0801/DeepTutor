"""Explicit authorization and bounded policy for API contract exploration."""

import ipaddress
import re
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator


class ContractExplorationRequest(BaseModel):
    spec_version_id: UUID
    environment: str = Field(..., description="具备明确测试授权的 offline/mock/test 环境名")
    base_url: str = Field(..., description="目标测试环境，不是文档抓取地址")
    auth_dataset_id: str = Field(..., description="由用户选择的数据集 ID，不接受助手自选")
    operations: list[str] = Field(..., min_length=1, max_length=30, description="METHOD /path 白名单")
    max_examples: int = Field(10, ge=1, le=20)
    rate_per_minute: int = Field(10, ge=1, le=30)
    workers: int = Field(1, ge=1, le=1)
    seed: int | None = Field(None, ge=0, le=2147483647)
    authorization_confirmed: bool = Field(False, description="明确允许本轮对目标环境发出受控请求")

    @field_validator("operations")
    @classmethod
    def validate_operations(cls, operations: list[str]) -> list[str]:
        for operation in operations:
            match = re.fullmatch(r"(GET|HEAD|OPTIONS) (/\S+)", operation.strip(), flags=re.I)
            if not match:
                raise ValueError("首批契约探索只允许白名单内的 GET/HEAD/OPTIONS 操作")
            if "${" in operation or ".." in operation:
                raise ValueError("操作白名单包含非法表达式")
        return list(dict.fromkeys(f"{operation.split(None, 1)[0].upper()} {operation.split(None, 1)[1]}"
                                  for operation in operations))

    @model_validator(mode="after")
    def validate_target(self) -> "ContractExplorationRequest":
        from deeptutor.testlab_backend.config.settings import settings

        if not self.authorization_confirmed:
            raise ValueError("必须明确确认本次测试授权；平台不会自动发起契约探索")
        if self.environment.lower() not in settings.contract_exploration_allowed_environments.split(","):
            raise ValueError("环境名称未在允许范围：offline/mock/test")
        if self.environment.lower() in {"production", "prod"}:
            raise ValueError("禁止生产契约探索")
        parsed = urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"} or parsed.username or parsed.password:
            raise ValueError("目标只能是普通 HTTP(S) 地址，不能在 URL 中携带凭证")
        host = (parsed.hostname or "").lower()
        if not re.fullmatch(r"[a-z0-9.-]+", host) or ":" in host:
            raise ValueError("只允许显式白名单内的主机名或 IPv4 地址")
        if any(token in self.base_url for token in ("39.107.51.102", ":50002", "10.99.135.249")):
            raise ValueError("生产网关或非授权内网测试站禁止由本入口发起请求")
        allowlist = {item.strip().lower() for item in settings.contract_exploration_allowed_hosts.split(",") if item.strip()}
        if host == "host.docker.internal" and not allowlist == {"host.docker.internal"}:
            raise ValueError("Docker 宿主网关不是默认可探索目标；必须在验证驱动中明确独立授权")
        if host not in allowlist:
            raise ValueError(f"目标主机不在明确白名单内：{host or '空主机'}")
        try:
            address = ipaddress.ip_address(host)
            if address.is_multicast or address.is_unspecified or address.is_link_local:
                raise ValueError("禁止多播、未指定或链路本地目标")
        except ValueError as exc:
            if "禁止" in str(exc):
                raise
        if parsed.path not in {"", "/"} or parsed.params or parsed.query or parsed.fragment:
            raise ValueError("目标只能是 origin，不携带路径、查询或片段")
        return self

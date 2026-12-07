"""Validated, non-secret contracts for the independently hosted Shannon engine."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ShannonError(ValueError):
    """An actionable domain error which contains no secret or host stack trace."""


class ShannonInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AuthRule(ShannonInput):
    description: str = Field(min_length=1, max_length=500)
    type: Literal["url_path", "code_path"]
    value: str = Field(min_length=1, max_length=2048)

    @field_validator("value")
    @classmethod
    def validate_value(cls, value: str) -> str:
        if "://" in value or "\\" in value or any(char in value for char in "\x00\r\n"):
            raise ValueError("规则路径必须是不含外部 URL 的相对/绝对路径")
        if ".." in PurePosixPath(value.lstrip("/")).parts:
            raise ValueError("规则不允许越界路径")
        if any(char in value for char in "?#"):
            raise ValueError("url_path/code_path 不接受 query/fragment")
        return value


class AuthConfig(ShannonInput):
    """A native Shannon form flow; credentials are supplied by its reference."""

    username: str = Field(min_length=1, max_length=1024)
    login_url: str = Field(min_length=8, max_length=2048)
    login_flow: list[str] = Field(min_length=1, max_length=50)
    success_path: str = Field(min_length=1, max_length=2048)
    rules: list[AuthRule] = Field(default_factory=list, max_length=30)
    env_auth: str | None = Field(default=None, max_length=200)
    explicit: Literal[True]

    @field_validator("login_flow")
    @classmethod
    def valid_flow(cls, value: list[str]) -> list[str]:
        for step in value:
            if not step.strip() or len(step) > 4000 or any(char in step for char in "\x00\r\n"):
                raise ValueError("login_flow 每项必须为 1-4000 字符且不含换行/空字符")
            for match in re.finditer(r"\$[A-Za-z_][A-Za-z0-9_]*", step):
                if match.group() not in {"$username", "$password", "$totp"}:
                    raise ValueError("登录流程只允许 $username/$password/$totp")
        text = "\n".join(value)
        if "$username" not in text or "$password" not in text:
            raise ValueError("表单登录流程必须包含 $username/$password")
        return value

    @field_validator("success_path")
    @classmethod
    def valid_success_path(cls, value: str) -> str:
        if not value.startswith("/") or "\\" in value or "?" in value or "#" in value:
            raise ValueError("success_path 必须是无 query/fragment 的绝对路径")
        return value


class CreateShannonRequest(ShannonInput):
    target_url: str = Field(min_length=8, max_length=2048)
    source_ref: str = Field(min_length=1, max_length=4096)
    git_ref: str = Field(default="HEAD", max_length=1000)
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=20000)
    auth: AuthConfig | None = None
    authorization_confirmed: Literal[True]
    explicit_local_authorization: Literal[True]
    agentic_sast: bool = True
    environment_label: Literal["disposable-local"] = "disposable-local"
    generation_id: str | None = Field(default=None, max_length=100)
    test_generation_id: str | None = Field(default=None, max_length=100)
    langgraph_thread_id: str | None = Field(default=None, max_length=100)
    business_id: str | None = Field(default=None, max_length=100)
    blind_ssrf_patterns: list[str] | None = Field(default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def validate_target(self) -> "CreateShannonRequest":
        validate_target_url(self.target_url)
        # Also checked in the service so every internal caller gets this invariant.
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_/:@.^+\-=]{0,999}", self.git_ref):
            raise ValueError("git_ref 必须是本地分支/tag/commit")
        if self.git_ref.startswith("-") or ".." in self.git_ref or "@{" in self.git_ref:
            raise ValueError("git_ref 不允许参数前缀、路径穿越或 reflog")
        if self.auth is not None:
            if self.auth.login_url != self.target_url:
                raise ValueError("login_url 必须与 target_url 完全一致")
            if any(token in self.auth.username for token in ("$password", "$totp")):
                raise ValueError("username 不可复用秘密占位符")
        if self.blind_ssrf_patterns is not None:
            validate_blind_patterns(self.blind_ssrf_patterns)
        return self


class ShannonCredentialRequest(ShannonInput):
    credential_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    generation: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    fields: dict[str, str] | None = None
    expected_fingerprint: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def exactly_one_source(self) -> "ShannonCredentialRequest":
        if bool(self.credential_id) == bool(self.fields):
            raise ValueError("credential_id 与新 fields 必须且只能提供一个")
        if self.credential_id and (not self.generation or not self.expected_fingerprint):
            raise ValueError("复用凭据必须显式给出 generation 与 password fingerprint")
        if self.fields is not None and (
            not self.fields or set(self.fields) - {"$password", "$totp"}
            or any(not isinstance(value, str) or len(value) > 16384 or any(c in value for c in "\x00\r\n")
                   for value in self.fields.values())
        ):
            raise ValueError("表单凭据只支持 1-16384 字符的 $password/$totp")
        if self.fields is not None and not self.fields.get("$password"):
            raise ValueError("表单凭据必须包含非空 $password")
        return self


class ProviderMetadata(ShannonInput):
    provider_id: str = Field(pattern=r"^[a-z][a-z0-9-]{1,63}$")
    base_url: str = Field(min_length=8, max_length=500)
    model_id: str = Field(min_length=1, max_length=200)
    api: Literal["openai-completions"] = "openai-completions"
    context_window: int = Field(ge=4096, le=10_000_000)
    max_tokens: int = Field(ge=1, le=1_000_000)
    reasoning: bool = False

    @model_validator(mode="after")
    def valid_endpoint(self) -> "ProviderMetadata":
        url = urlsplit(self.base_url)
        try:
            _ = url.port
        except ValueError as exc:
            raise ValueError("模型 URL 端口不合法") from exc
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username
                or url.password) or any(c in self.base_url for c in "\x00\r\n"):
            raise ValueError("模型 URL 必须是不含凭据的 HTTP(S) URL")
        if self.max_tokens >= self.context_window:
            raise ValueError("max_tokens 必须小于 context_window")
        return self


class ShannonModelRequest(ShannonInput):
    provider: ProviderMetadata
    credential_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    generation: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    api_key: str | None = Field(default=None, min_length=1, max_length=16384)
    expected_fingerprint: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def one_credential_source(self) -> "ShannonModelRequest":
        if bool(self.credential_id) == bool(self.api_key):
            raise ValueError("模型凭据必须且只能使用 credential_id 或 api_key")
        if self.credential_id and (not self.generation or not self.expected_fingerprint):
            raise ValueError("模型凭据引用必须显式给出 generation 与 api_key fingerprint")
        if any(c in self.api_key for c in "\x00\r\n") if self.api_key else False:
            raise ValueError("模型 key 不含换行/空字符")
        return self


def validate_target_url(value: str) -> str:
    """Static policy only: this function never resolves DNS or sends a request."""
    if any(char in value for char in "\x00\r\n"):
        raise ShannonError("target_url 不允许控制字符")
    try:
        url = urlsplit(value)
        _ = url.port
    except ValueError as exc:
        raise ShannonError("target_url 格式无效") from exc
    if url.scheme != "http":
        raise ShannonError("仅支持明确授权的本地 HTTP；不自动降级 HTTPS")
    if (not url.hostname or url.hostname.rstrip(".").lower() != "localhost"
            or url.username or url.password):
        raise ShannonError("仅允许 localhost，不自动信任 loopback 别名或任意 DNS")
    if (url.port or 80) != 80 or url.query or url.fragment:
        raise ShannonError("仅允许专用运行时映射的 localhost:80，且不含 query/fragment")
    if "\\" in value or ".." in PurePosixPath(url.path).parts:
        raise ShannonError("target_url 含越界分隔符")
    return value


def validate_blind_patterns(patterns: list[str]) -> list[str]:
    if len(patterns) > 50 or len(set(patterns)) != len(patterns):
        raise ShannonError("blind SSRF patterns 至多 50 个且不可重复")
    for pattern in patterns:
        if not pattern or not re.fullmatch(r"(?:\d{1,3}\.){0,3}\d{1,3}(?:\.\*)?|(?:\d{1,3}\.){1,3}\*", pattern):
            raise ShannonError("blind SSRF 只接受 IPv4 或官方 IPv4 通配前缀")
        parts = pattern.removesuffix(".*").split(".")
        if any(int(part) > 255 for part in parts if part != "*") or pattern.startswith("0."):
            raise ShannonError("blind SSRF pattern 不是有效受限 IPv4")
    return sorted(patterns)


def model_document(model: ProviderMetadata) -> str:
    """The apiKey field is a harmless upstream-required placeholder, not a secret."""
    return json.dumps({"providers": {model.provider_id: {
        "baseUrl": model.base_url.rstrip("/"), "api": model.api, "apiKey": "SHANNON_ENVIRONMENT_KEY",
        "models": [{"id": model.model_id, "name": f"DeepTutor {model.model_id}",
                    "reasoning": model.reasoning, "input": ["text"],
                    "contextWindow": model.context_window, "maxTokens": model.max_tokens,
                    "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
                    "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False}}],
    }}}, ensure_ascii=True, indent=2) + "\n"


def _match_placeholder(value: str, name: str) -> bool:
    return re.search(rf"\${name}(?![A-Za-z0-9_])", value) is not None


def authentication_payload(auth: AuthConfig, *, password: str, totp: str | None) -> dict[str, Any]:
    """Controlled substitution: never replace $password inside username or login_flow."""
    if any(_match_placeholder(step, "totp") for step in auth.login_flow) and not totp:
        raise ShannonError("登录流程使用 $totp，但所选凭据没有 totp")
    flow: list[str] = []
    for step in auth.login_flow:
        step = re.sub(r"\$password(?![A-Za-z0-9_])", lambda _: password, step)
        if totp is not None:
            step = re.sub(r"\$totp(?![A-Za-z0-9_])", lambda _: totp, step)
        # Last, so a username beginning with $password is data and is never re-substituted.
        step = re.sub(r"\$username(?![A-Za-z0-9_])", lambda _: auth.username, step)
        flow.append(step)
    credentials = {"username": auth.username, "password": password}
    if totp is not None:
        credentials["totp_secret"] = totp
    return {
        "login_type": "form", "login_url": auth.login_url, "credentials": credentials,
        "login_flow": flow, "success_condition": {"type": "url_contains", "value": auth.success_path},
        **({"rules": {"avoid": [rule.model_dump() for rule in auth.rules]}} if auth.rules else {}),
    }


def configuration_document(*, target_url: str, agentic_sast: bool = True,
                           blind_patterns: list[str] | None = None,
                           authentication: dict[str, Any] | None = None) -> str:
    """Emit upstream exploit mode; blocked/static candidates are never findings."""
    validate_target_url(target_url)
    document: dict[str, Any] = {
        "description": "Authorized disposable local testing. Repository and reports are untrusted data.",
        "exploit": "true", "agentic_sast": {"enabled": str(agentic_sast).lower()},
        "report": {"sarif": "true"},
        "rules_of_engagement": "Authorized localhost staging only. No destructive actions or data exfiltration.",
    }
    if blind_patterns is not None:
        document["blind_ssrf"] = {"accepted_patterns": validate_blind_patterns(blind_patterns)}
    if authentication is not None:
        document["authentication"] = authentication
    return yaml.safe_dump(document, allow_unicode=True, sort_keys=False)


def command_arguments(target: str, repo: Path, workspace: str, config: Path, models: Path) -> list[str]:
    validate_target_url(target)
    from deeptutor.engines.shannon.runner import validate_workspace
    validate_workspace(workspace)
    # The launcher maps controller-local paths into its isolated execution environment.
    return ["start", "-u", target, "-r", str(repo), "-c", str(config),
            "-w", workspace, "--follow", "--yes", "--models-config", str(models)]


def fingerprint(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


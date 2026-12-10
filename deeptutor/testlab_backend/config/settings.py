"""
应用配置管理

使用 Pydantic Settings 管理应用配置,支持环境变量和 .env 文件
"""

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Optional
from urllib.parse import quote

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from deeptutor.testlab_backend.config.quality_eval_settings import (
    QualityEvalSettingsMixin,
)

# A checkout owns its configuration. A legacy configuration can still be used
# deliberately through TESTLAB_ENV_FILE, never as a machine-specific default.
_ROOT_ENV = Path(
    os.environ.get("TESTLAB_ENV_FILE")
    or Path(__file__).resolve().parents[3] / ".env"
).expanduser().resolve()


class Settings(QualityEvalSettingsMixin, BaseSettings):
    """应用配置类（融合 quality_eval mixin 暴露质量评测/裁判模型 配置）"""

    model_config = SettingsConfigDict(
        env_file=str(_ROOT_ENV),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # 应用基础配置
    app_name: str = "AI 自动化测试平台"
    app_version: str = "0.1.0"
    app_port: int = 8001
    debug: bool = False
    api_prefix: str = "/api/v2"

    # PostgreSQL 数据库配置
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "postgres"
    postgres_password: str = "postgres"
    postgres_db: str = "ai_test_platform_db"

    @property
    def _postgres_netloc(self) -> str:
        host = self.postgres_host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return (
            f"{quote(self.postgres_user, safe='')}:{quote(self.postgres_password, safe='')}"
            f"@{host}:{self.postgres_port}"
        )

    @property
    def postgres_url(self) -> str:
        """Encode credentials as a URI without changing application host values."""
        return f"postgresql+asyncpg://{self._postgres_netloc}/{quote(self.postgres_db, safe='')}"

    @property
    def postgres_sync_url(self) -> str:
        """Encode the same URI using Alembic's synchronous PostgreSQL scheme."""
        return f"postgresql://{self._postgres_netloc}/{quote(self.postgres_db, safe='')}"

    # MongoDB 配置(测试用例版本历史/审计日志)
    mongodb_host: str = "localhost"
    mongodb_port: int = 27017
    mongodb_user: Optional[str] = None
    mongodb_password: Optional[str] = None
    mongodb_db: str = "ai_test_management"

    @property
    def mongodb_url(self) -> str:
        """获取 MongoDB 连接 URL"""
        if self.mongodb_user and self.mongodb_password:
            return (
                f"mongodb://{self.mongodb_user}:{self.mongodb_password}"
                f"@{self.mongodb_host}:{self.mongodb_port}"
            )
        return f"mongodb://{self.mongodb_host}:{self.mongodb_port}"

    # 速率限制配置
    rate_limit_requests: int = 300  # 每分钟最大请求数
    rate_limit_window: int = 60  # 时间窗口(秒)

    # 分页配置
    pagination_default_size: int = 30
    pagination_max_size: int = 300

    @property
    def default_page_size(self) -> int:
        """获取默认分页大小(别名)"""
        return self.pagination_default_size

    @property
    def max_page_size(self) -> int:
        """获取最大分页大小(别名)"""
        return self.pagination_max_size

    # CORS 配置。类型放宽为 str | list[str] | None:融合进 DeepTutor 后,基座
    # runtime_settings 会把 CORS_ORIGINS 注入进程环境(逗号分隔,空列表时为
    # 空字符串),pydantic-settings 对 list 类型强制 JSON 解析会直接失败;
    # 放宽后由 validator 统一归一化,空值走默认列表(cors_origin_list)。
    cors_origins: str | list[str] | None = None

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _tolerate_cors_origins(cls, v):
        if v is None:
            return v
        if isinstance(v, str):
            s = v.strip()
            if not s:
                return None
            if s.startswith("["):
                try:
                    return json.loads(s)
                except Exception:
                    pass
            parts = [p.strip() for p in s.split(",") if p.strip()]
            return parts or None
        if isinstance(v, (list, tuple)):
            return list(v) or None
        return v

    @property
    def cors_origin_list(self) -> list[str]:
        value = self.cors_origins
        if value is None:
            return ["http://localhost:3000", "http://localhost:8080"]
        if isinstance(value, str):
            return [value.strip()] if value.strip() else []
        return value

    # JWT 配置(用于认证)
    secret_key: str = "dev-secret-change-me-in-prod-1234567890"
    algorithm: str = "HS256"
    access_token_expire_minutes: int = 10080  # 7 天
    jwt_audience: str = "langgraph-dev"

    # 本机免登开关:true 时后端认证依赖直接映射默认管理员,前端 middleware 不拦未登录访问
    # (env AUTH_DISABLED 可切回;2026-10-30 用户拍板本机关登录——仅限本机开发,上生产必须改回 False)
    auth_disabled: Optional[bool] = None

    @model_validator(mode="before")
    @classmethod
    def _resolve_explicit_auth_switch(cls, values):
        if not isinstance(values, dict):
            return values
        enabled_values = {
            str(key).casefold(): str(value).strip().casefold()
            for key, value in values.items()
            if str(key).casefold() in {"auth_enabled", "deeptutor_auth_enabled"}
        }
        if enabled_values:
            if len(set(enabled_values.values())) > 1:
                raise ValueError("AUTH_ENABLED 与 DEEPTUTOR_AUTH_ENABLED 不能互相矛盾")
            enabled = next(iter(enabled_values.values()))
            if enabled not in {"1", "true", "yes", "on",
                               "0", "false", "no", "off"}:
                raise ValueError("AUTH_ENABLED 必须是有效布尔值")
            disabled_value = "false" if enabled in {"1", "true", "yes", "on"} else "true"
            explicit_disabled = next(
                (str(value) for key, value in values.items()
                 if str(key).casefold() == "auth_disabled"), None,
            )
            if (
                explicit_disabled is not None
                and str(explicit_disabled).strip().casefold() != disabled_value
            ):
                raise ValueError("AUTH_ENABLED 与 AUTH_DISABLED 不能互相矛盾")
            return {**values, "auth_disabled": disabled_value}
        return values

    @property
    def authentication_disabled(self) -> bool:
        return False if self.auth_disabled is None else self.auth_disabled

    # 默认测试用户配置(开发环境使用)
    default_user_id: str = "00000000-0000-0000-0000-000000000001"
    default_user_email: str = "admin@test.com"
    default_user_name: str = "管理员"

    # Agent 内部工具调用的静态令牌(请求头 X-Internal-Token,仅本机内部使用)
    internal_api_token: Optional[str] = None

    # apitest 框架:脚本执行时 base_url 可回退读取的平台数据集名(对应 env APITEST_ENV_DATASET)
    # 由执行链路注入到 pytest 子进程;留空则 base_url 只走 APITEST_BASE_URL/ENV_CONFIG
    apitest_env_dataset: str = ""

    # apitest 框架:平台 REST 门渖地址(对应 env PLATFORM_REST_URL),
    # 执行链路注入给 pytest 子进程读平台数据集
    platform_rest_url: str = ""
    langgraph_api_url: str = ""
    langgraph_api_external_url: str = ""

    @model_validator(mode="after")
    def _default_service_endpoints(self) -> "Settings":
        backend_port = os.environ.get("TESTLAB_BACKEND_PORT", "8200").strip() or "8200"
        langgraph_port = os.environ.get("TESTLAB_LANGGRAPH_PORT", "2026").strip() or "2026"
        if not self.platform_rest_url:
            self.platform_rest_url = f"http://127.0.0.1:{backend_port}"
        if not self.langgraph_api_url:
            self.langgraph_api_url = self.langgraph_api_external_url or f"http://127.0.0.1:{langgraph_port}"
        return self

    # MinIO 对象存储配置(附件上传,可选)
    minio_endpoint: str = "localhost:9000"
    minio_access_key: str = "minioadmin"
    minio_secret_key: str = "minioadmin"
    minio_bucket: str = "test-management"
    minio_secure: bool = False
    minio_region: Optional[str] = None

    # 附件配置
    attachment_max_size: int = 50 * 1024 * 1024  # 50 MB
    attachment_allowed_types: list[str] = [
        "image/jpeg", "image/png", "image/gif", "image/webp",
        "application/pdf", "application/zip", "application/x-rar-compressed",
        "text/plain", "text/csv",
        "application/msword", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.ms-excel", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ]

    # PDF 解析配置
    enable_pdf_multimodal: bool = False

    # 大模型配置
    # 文本模型:优先使用 OpenAI 兼容接口(llm_api_base 非空时),
    # 否则回退到 DeepSeek 官方 API
    llm_model: str = "kimi-k3"
    llm_api_base: Optional[str] = None
    llm_api_key: Optional[str] = None
    deepseek_api_key: Optional[str] = None

    # 图片解析模型(OpenAI 兼容接口,用于 ChatOpenAI)
    image_parser_api_base: Optional[str] = None
    image_parser_api_key: Optional[str] = None
    image_parser_model: Optional[str] = None

    # Midscene 视觉模型(火山引擎 ARK,OpenAI 兼容接口)
    # 留空时回退复用 image_parser_* 的 ARK 凭证
    midscene_model_api_key: Optional[str] = None
    midscene_model_api_base: Optional[str] = None
    midscene_model_name: Optional[str] = None

    @model_validator(mode="after")
    def _midscene_fallback_to_image_parser(self) -> "Settings":
        if not self.midscene_model_api_key:
            self.midscene_model_api_key = self.image_parser_api_key
        if not self.midscene_model_api_base:
            self.midscene_model_api_base = self.image_parser_api_base
        if not self.midscene_model_name:
            self.midscene_model_name = self.image_parser_model
        return self

    @model_validator(mode="after")
    def _normalize_testcase_workspace_root(self) -> "Settings":
        """拨正 testcase 工作目录的合并遗留指向。

        老 .env(_DEFAULT_ATPI_ENV) 里 TESTCASE_WORKSPACE_ROOT 是绝对路径
        D:/A-lvrong/PythonProject/ai-automatic-test-platform/backend/workspace/testcase,
        会让 testcase_generator_agent 的 memory 落回旧项目。自 2026-11-06 合并
        后该目录只读不写,新工作统一落到 DeepTutor 本身的 backend/workspace/testcase。
        本 validator:若解析到的根路径仍指向旧平台,就改写为 DeepTutor 相对路径
        (其余自定义指向——比如显式指向某绝对隔离盘——保留)。
        """
        try:
            current = Path(self.testcase_workspace_root).resolve()
        except Exception:  # noqa: BLE001
            return self
        old_root = Path(r"D:\A-lvrong\PythonProject\ai-automatic-test-platform").resolve()
        try:
            current.relative_to(old_root)
        except ValueError:
            return self  # 不在旧平台下,自定义指向保留
        # 改写为 DeepTutor 下相对路径,默认 "backend/workspace/testcase"
        deeptutor_root = Path(__file__).resolve().parents[3]
        fallback = (deeptutor_root / "backend" / "workspace" / "testcase").resolve()
        self.testcase_workspace_root = str(fallback)
        return self

    @property
    def midscene_enabled(self) -> bool:
        return bool(self.midscene_model_api_key and self.midscene_model_api_base and self.midscene_model_name)

    # 测试用例生成 (Testcase Agent) 工作目录与 Skills 根目录
    # 注意:虽然 _DEFAULT_ATPI_ENV 可能从旧项目 .env 读到 testcase_workspace_root
    # 的绝对路径指向旧 ai-automatic-test-platform,但 model_validator
    # (_normalize_testcase_workspace_root)会把它拨回 DeepTutor 本地。
    # 老 workspace 自 2026-11-06 合并起冷备,不再写入(见合并约定)。
    testcase_workspace_root: str = "backend/workspace/testcase"
    testcase_skills_root: str = ".claude/skills"

    # 接口测试 (API Agent) 工作目录与 Skills 根目录
    api_workspace_root: str = "backend/workspace/apitest"
    api_skills_root: str = ".claude/skills"
    # 契约工具固定版本；命令可用 JSON 数组覆盖，不能给指定路径加远端拉取。
    oasdiff_command: str = '["docker", "run", "--rm", "-i", "tufin/oasdiff:1.41.0"]'
    oasdiff_timeout_seconds: int = 60
    # Pinned upstream plus sqlite-libs required by --rate-limit; build via
    # scripts/schemathesis-runtime.Dockerfile on each authorized tool host.
    schemathesis_command: str = '["docker", "run", "--rm", "-i", "testlab/schemathesis:4.18.2-20261201"]'
    schemathesis_timeout_seconds: int = 300
    contract_exploration_max_examples: int = 20
    contract_exploration_max_rate_per_minute: int = 30
    contract_exploration_allowed_environments: str = "offline,mock,test"
    # Host names are an explicit allowlist; no DNS for arbitrary private hosts,
    # and no inference that a private IP is necessarily a permitted test system.
    contract_exploration_allowed_hosts: str = "localhost,127.0.0.1"

    # Web 测试 (web_mcp Agent) 工作目录与 Skills 根目录
    web_mcp_workspace_root: str = "backend/workspace/web_mcp"
    web_mcp_root: str = "backend/workspace/web_mcp"
    web_mcp_skills_root: str = ".claude/skills"
    # @playwright/mcp 常驻 HTTP 服务(8931)的接入改由 MCP 服务库注册(slug=playwright)+绑定注入,
    # 不再走本配置项(stdio 在 langgraph server 的 SelectorEventLoop 下仍硬不可用)。

    # Web CLI 测试工作目录与 Skills 根目录
    web_cli_workspace_root: str = "backend/workspace/web_cli"
    web_cli_skills_root: str = ".claude/skills/web_cli"

    # 性能测试 (Perf Agent) 工作目录(压测脚本落盘)与 Skills 根目录
    perf_workspace_root: str = "backend/workspace/perftest"
    perf_skills_root: str = ".claude/skills"

    # 定时测试任务智能体相关路径
    scheduler_workspace_root: str = "backend/workspace/scheduler"
    scheduler_skills_root: str = ".claude/skills"
    # EvalScope 解释器:大模型压测脚本的执行 python(llm 类别走 EvalScope)。
    # 本机企业 Device Guard/WDAC 策略会拦截新建 venv 的 python.exe(CreateProcess WinError 4551),
    # 白名单内的解释器只有平台自身 .venv 等既有环境,故默认用平台 venv;
    # editdistance 无 cp313 Windows wheel,evalscope 全套依赖改为安装到
    # perf_evalscope_pythonpath 指向的隔离 target 目录(其中 editdistance 为 rapidfuzz 垫片),
    # 执行子进程时以 PYTHONPATH 注入。两者相对路径均锚定仓库根。
    perf_evalscope_python: str = ".venv/Scripts/python.exe"
    perf_evalscope_pythonpath: str = "backend/workspace/evalscope-deps"
    # 随机输入档位的 tokenizer(HF id 或本地路径);配置后 llm 场景可用 min/max_prompt_length 档位防前缀缓存
    perf_llm_tokenizer: str = ""
    # 压测并发安全上限(超出时配置校验显式报错,不静默截断)。注意并发 ≠ QPS:
    # 实际 QPS ≈ 并发 / 单请求平均时延(秒);LLM 场景调高上限前先确认被测服务端
    # 批处理能力(如 llama-server --parallel / continuous batching),否则排队时延会吃掉吞吐
    perf_max_concurrency_llm: int = 500
    perf_max_concurrency_agent: int = 10
    perf_max_concurrency_business: int = 100
    # 单场景压测时长上限(秒):七天长稳；不使用另一个总进程墙钟强杀执行器。
    perf_max_duration_seconds: int = 604800

    # Android 测试工作目录与 Skills 根目录
    android_workspace_root: str = "backend/workspace/android"
    android_skills_root: str = ".claude/skills/android"

    # 渗透测试(Security Agent)工作目录与 Skills 根目录
    security_workspace_root: str = "backend/workspace/security"
    security_skills_root: str = ".claude/skills/security"

    # 技能库:外部安装技能的存储根目录(内置技能在 .claude/skills/<组>/ 下)
    skill_store_root: str = "backend/workspace/skill-store"
    # git 克隆超时秒数
    skill_git_timeout: int = 120
    # MCP 绑定在 agent 侧的热缓存 TTL 秒数
    mcp_binding_cache_ttl: int = 15


@lru_cache
def get_settings() -> Settings:
    """获取配置单例"""
    return Settings()


settings = get_settings()

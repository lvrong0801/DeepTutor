"""Explicit testcase-only DSH composition; importing changes no application."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
from dataclasses import dataclass, field, replace
from pathlib import Path
from uuid import UUID, uuid4

from deeptutor.testlab_backend.agents._shared.cli_capability import AgentCapabilityView
from deeptutor.testlab_backend.provider.agent_contracts import (
    PreparedRuntime, TrustedJsExpression, install_dsh_domain_preload,
    represent_trusted_js_expression,
    cli_manifest_for_dsh,
)

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from typing import TYPE_CHECKING
import yaml

# Provider readiness and grant lifecycle must not import a complete CLI stack.
# The real DSH asset configuration is required only when actually preparing a run.
if TYPE_CHECKING:
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import DshAgentAssets
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import TestcaseSessionEvidence


class _JsExpression(TrustedJsExpression):
    """Testcase Host's explicit expression subtype for its safe Dumper."""


class _AuthorizationDumper(yaml.SafeDumper):
    pass


_AuthorizationDumper.add_representer(
    _JsExpression,
    represent_trusted_js_expression,
)
from deeptutor.testlab_backend.models.project import Project
from deeptutor.testlab_backend.provider.config import ProviderSettings
from deeptutor.testlab_backend.provider.contracts import (
    BRIDGE_AUDIENCE, PROVIDER_AUDIENCE, RuntimeBinding,
)
from deeptutor.testlab_backend.provider.grants import issue_registered_grant, provision_run_grant
from deeptutor.testlab_backend.provider.http import configure_provider_app
from deeptutor.testlab_backend.provider.models import DomainRunGrant

TESTCASE_AGENT = "testcase_generator_agent"
_PACKAGE_DIRECTORY = Path(__file__).resolve().parent.parent / "dsh_plugins" / "domains" / "testcase"
_ENVIRONMENT_FLAG = "TESTLAB_DSH_TESTCASE_HOST_ENABLED"
_ENDPOINT_ENV = "TESTLAB_DSH_TESTCASE_HOST_ENDPOINT"
_PROVIDER_TOKEN_ENV = "TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN"
_BRIDGE_TOKEN_ENV = "TESTLAB_DSH_TESTCASE_BRIDGE_TOKEN"
_CREATE_PLUGIN_IDS = frozenset({
    "system-prompt", "skill-filesystem", "agent-default-model", "llm-pi-ai",
    # An explicit Web guard row is selected by _web_guard_rows(), including
    # the renderer's `insert` representation rather than a direct row ID.
})
logger = logging.getLogger(__name__)


def _web_guard_rows(rows: list[dict]) -> list[dict]:
    """Read the exact rendered activation row, never probe a preload string."""
    selected = [
        row for row in rows
        if row.get("id") == "testlab-tool-guard"
        or any(
            item.get("id") == "testlab-tool-guard"
            for item in row.get("insert", []) if isinstance(item, dict)
        )
    ]
    if len(selected) > 1:
        raise RuntimeError("testcase composition declares the Web guard more than once")
    return selected


def _session_id(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("testcase Session identity must be text")
    try:
        parsed = UUID(value.removeprefix("session-"))
    except ValueError as error:
        raise ValueError("testcase Session identity must contain a UUID") from error
    if value != f"session-{parsed}":
        raise ValueError("testcase Session identity must be canonical")
    return value


def _create_only_rows(rows: list[dict], *, plugin: dict, cwd: Path) -> list[dict]:
    """Select already-rendered trusted rows, not model-supplied configuration."""
    selected = [
        *(row for row in rows if row.get("id") in _CREATE_PLUGIN_IDS),
        *_web_guard_rows(rows),
    ]
    required = {"system-prompt", "agent-default-model", "llm-pi-ai"}
    selected_ids = [row.get("id") for row in selected]
    if not required.issubset(selected_ids) or len(selected_ids) != len(set(selected_ids)):
        raise RuntimeError("testcase create-only patch lacks the prepared prompt/model configuration")
    disabled = {
        "headless-startup", "headless-runner",
        "tool-pwsh", "tool-bash", "tool-edit_file", "tool-fs",
        # No file, shell, workflow or subagent tools are needed to create an
        # empty Session. These Entries remain disabled, not merely unexecuted.
        "working-directory", "tool-working-directory", "fs-sandbox",
        "tool-fs-search", "agent-instructions", "tool-skill", "subagent",
        "subagent-spawn-in-process", "subagent-fork-in-process",
        "tool-subagent-control", "tool-subagent", "tool-subagent-fork",
        "pwsh-sandbox", "permission", "ptc-runtime", "workflow-ptc",
        "tool-workflow",
    }
    return [
        *[{"id": name, "disabled": True} for name in sorted(disabled)],
        {
            "id": "sandbox-policy", "inject": [],
            "config": {"mode": "read-only", "workspaceRoot": cwd.as_posix()},
        },
        {"id": "fs-local", "config": {"cwd": cwd.as_posix()}},
        plugin,
        *selected,
    ]


async def _revoke_after_failure(run_id: str, session_factory) -> None:
    cleanup = asyncio.create_task(_revoke_registered_run(run_id, session_factory))
    # Only the wait is interrupted by caller cancellation; this Task owns exactly
    # one ORM revoke. The surrounding stream still determines the caller outcome.
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            pass
        except Exception:
            # A completed child can raise here before the next loop condition.
            # The final result inspection below owns its single diagnostic log.
            pass
    try:
        cleanup.result()
    except Exception:
        # The separate revoke task is the single side-effect owner. Log its
        # failure here so composition cancellation cannot hide a leaked grant;
        # the surrounding run keeps its original result or business exception.
        logger.error("testcase grant cleanup failed after composition error", exc_info=True)


async def _revoke_registered_run(run_id: str, session_factory) -> None:
    from deeptutor.testlab_backend.provider.grants import revoke_run_grant

    async with session_factory() as db:
        try:
            if not await revoke_run_grant(db, run_id):
                raise RuntimeError("cannot revoke a missing testcase Host grant")
            await db.commit()
        except Exception:
            await db.rollback()
            raise


@dataclass(frozen=True)
class PreparedTestcaseHost:
    session_id: str
    assets: DshAgentAssets
    environment: dict[str, str] = field(repr=False)
    run_id: str
    domain_evidence: TestcaseSessionEvidence | None = None


async def revoke_testcase_host_run(
    run: PreparedTestcaseHost, *, session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Shield this run's own revoke while propagating ordinary cleanup failures."""
    cleanup = asyncio.create_task(_revoke_registered_run(run.run_id, session_factory))
    cancelled = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            cancelled = True
        except Exception:
            # The independent task owns the revoke; inspect its outcome below.
            pass
    try:
        cleanup.result()
    finally:
        if cancelled:
            # Repeated caller cancellation never cancels the already-started
            # revoke task, but is still visible to the outer run.
            raise asyncio.CancelledError()


class TestcaseHostSettings(BaseModel):
    """A separate opt-in; Provider and Host routes remain independently off."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    provider: ProviderSettings = Field(default_factory=ProviderSettings)
    endpoint: str | None = None
    package_path: Path = _PACKAGE_DIRECTORY
    node_bin: str = Field(default_factory=lambda: shutil.which("node") or "node")

    @model_validator(mode="after")
    def validate_activation(self) -> "TestcaseHostSettings":
        if not self.enabled:
            return self
        if not self.provider.enabled or not self.provider.host_enabled:
            raise ValueError("testcase composition requires both Provider and Host")
        if not self.endpoint or not self.endpoint.startswith("http://127.0.0.1:"):
            raise ValueError("testcase composition requires an explicit loopback HTTP endpoint")
        if not (self.package_path / "lib" / "index.js").is_file():
            raise ValueError("testcase domain package has not been built")
        return self

    @classmethod
    def from_environment(cls) -> "TestcaseHostSettings":
        enabled = os.environ.get(_ENVIRONMENT_FLAG, "").lower() in ("1", "true", "yes")
        # Read the ProviderSettings environment only; never log its secret.
        enabled_text = os.environ.get("TESTLAB_DSH_TESTCASE_HOST_ENABLED", "")
        if enabled_text.lower() not in ("", "0", "false", "no", "1", "true", "yes"):
            raise ValueError("invalid testcase composition switch")
        return cls(
            enabled=enabled, provider=ProviderSettings(),
            endpoint=os.environ.get(_ENDPOINT_ENV) or None,
            node_bin=os.environ.get("TESTLAB_DSH_NODE_BIN") or shutil.which("node") or "node",
        )


def testcase_host_enabled() -> bool:
    return TestcaseHostSettings.from_environment().enabled


def mount_testcase_host(app: FastAPI, settings: TestcaseHostSettings) -> None:
    """Mount private routes only in an explicitly configured app lifecycle."""
    if settings.enabled:
        configure_provider_app(app, settings.provider)


@dataclass(frozen=True)
class TestcaseHostRun:
    """Opaque run-scoped authorization, session identity and package location."""

    binding: RuntimeBinding
    endpoint: str
    package_path: Path
    def patch_row(self) -> dict:
        # Only synchronous environment lookups are serialized as expressions;
        # no token value or signing material enters the patch.
        return {
        "insert": [{
            "id": "testlab-domain-testcase",
                "name": (self.package_path / "lib" / "index.js").as_uri(),
                "config": {
                    "bindings": [{
                        "metadata": self.binding.model_dump(mode="json", by_alias=True),
                        "sessionIds": [self.binding.session_id],
                    }],
                    "provider": {"id": "testcase-provider", "endpoint": self.endpoint},
                    "bridge": {"endpoint": self.endpoint, "requestTimeoutMs": 10000},
                    "authorize": _JsExpression(
                        "async (operation) => globalThis.__testlabTestcaseAuthorize(operation)"
                    ),
                    "bridgeAuthorization": _JsExpression(
                        "'Bearer ' + globalThis.__testlabTestcaseBridgeAuthorization()"
                    ),
                },
            }],
        }

    def assets(self, assets: DshAgentAssets) -> DshAgentAssets:
        if assets.agent_slug != TESTCASE_AGENT:
            raise ValueError("testcase domain composition is restricted to testcase")
        # This synchronous entry is a sibling of systemPrompt/tools/skills.
        # The original CRUD filter covers only create/update; batches and
        # unrelated existing capabilities keep their established path.
        return replace(
            assets, replace_testcase_crud=True, enable_tool_guards=True,
            extra_patch_rows=[*assets.extra_patch_rows, self.patch_row()],
        )


async def provision_testcase_binding(
    db: AsyncSession, *, session_id: str, context: dict,
    signing_key: str,
) -> tuple[RuntimeBinding, DomainRunGrant]:
    """Resolve the authenticated project UUID, not a user-controlled alias."""
    project = None
    supplied_id = str(context.get("project_id") or "")
    if supplied_id:
        try:
            project_id = UUID(supplied_id)
        except ValueError as error:
            from deeptutor.testlab_backend.provider.errors import permission_denied
            raise permission_denied() from error
        project = await db.get(Project, project_id)
    else:
        project = (await db.execute(select(Project).where(
            Project.identifier == str(context.get("project_identifier") or ""),
        ))).scalar_one_or_none()
    if (
        project is None
        or project.identifier != str(context.get("project_identifier") or project.identifier)
        or str(context.get("user_id") or "") == ""
    ):
        from deeptutor.testlab_backend.provider.errors import permission_denied
        raise permission_denied()
    binding = RuntimeBinding(
        domain="testcase", runId=uuid4().hex, sessionId=session_id,
        projectId=str(project.id), userId=str(context.get("user_id") or ""),
    )
    grant = await provision_run_grant(db, binding, secret_key=signing_key)
    # No commit here: the caller owns exactly one transaction and can revoke
    # on downstream composition failure without hiding an exception.
    return binding, grant


async def prepare_testcase_host_run(
    assets: DshAgentAssets, prepared: PreparedRuntime, new_session: bool,
    context: dict, dsh_home: Path, config: TestcaseHostSettings,
    *, thread_id: str, existing_session: str | None = None,
    session_factory: async_sessionmaker[AsyncSession],
    ) -> PreparedTestcaseHost | None:
    """Bind the exact Session before DSH creation; never execute a model task."""
    if assets.agent_slug != TESTCASE_AGENT or not config.enabled:
        return None
    # This path owns the complete CLI/LangChain composition. Lightweight
    # Provider/grant tests never import it just to check their own boundaries.
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import (
        DshConfig, _load_dsh_rows,
    )
    config = config.model_copy(update={"package_path": config.package_path.resolve()})
    if not (config.package_path / "lib" / "index.js").is_file():
        raise RuntimeError("testcase native package has not been built")
    await assert_testcase_host_ready(config)
    dsh_patch = prepared.execution_root / "cordis.patch.yml" if prepared.execution_root else None
    if dsh_patch is None or not dsh_patch.is_file():
        raise RuntimeError("testcase Session composition requires the prepared patch")
    session_id = existing_session or (f"session-{uuid4()}" if new_session else None)
    if session_id is None:
        raise RuntimeError("testcase Session ID is required")
    try:
        _session_id(session_id)
    except ValueError as error:
        raise ValueError("testcase Session ID must be a canonical UUID identity") from error
    if new_session and existing_session is not None:
        raise ValueError("new testcase Session cannot reuse an existing identity")
    grant = None
    try:
        async with session_factory() as db:
            try:
                binding, grant = await provision_testcase_binding(
                    db, session_id=session_id, context=context,
                    signing_key=config.provider.require_signing_key(),
                )
                await db.commit()
            except Exception:
                await db.rollback()
                raise
        provider_token = issue_registered_grant(
            grant, audience=PROVIDER_AUDIENCE,
            secret_key=config.provider.require_signing_key(),
        )[0]
        bridge_token = issue_registered_grant(
            grant, audience=BRIDGE_AUDIENCE,
            secret_key=config.provider.require_signing_key(),
        )[0]
        run = TestcaseHostRun(
            binding=binding, endpoint=config.endpoint or "", package_path=config.package_path,
        )
        prepared_run = PreparedTestcaseHost(
            session_id=session_id, assets=run.assets(assets),
            environment={_PROVIDER_TOKEN_ENV: provider_token, _BRIDGE_TOKEN_ENV: bridge_token},
            run_id=binding.run_id,
        )
        if new_session:
            from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DshWebAgentExecutor
            from deeptutor.testlab_backend.agents.web_mcp.dsh_driver_generic import _session_cwd

            if prepared.execution_root is None:
                raise RuntimeError("testcase Session creation requires an execution directory")
            cwd = _session_cwd(TESTCASE_AGENT, thread_id)
            creation_patch = prepared.execution_root / "cordis.create-session.yml"
            created_rows = _load_dsh_rows(dsh_patch)
            writes = _create_only_rows(
                created_rows, plugin=run.patch_row(), cwd=cwd,
            )
            creation_patch.write_text(yaml.dump(
                writes, Dumper=_AuthorizationDumper, sort_keys=False,
                allow_unicode=True,
            ), encoding="utf-8")
            preload = prepared.execution_root / "testcase-create-auth.cjs"
            install_testcase_preload(
                preload, config.package_path, node_bin=config.node_bin,
                enable_web_guard=bool(_web_guard_rows(created_rows)),
            )
            executor = DshWebAgentExecutor(DshConfig(
                dsh_home=dsh_home, dsh_patch=creation_patch, cwd=cwd,
                preload_script=preload, node_bin=config.node_bin,
            ))
            created_id, created_cwd, evidence = await executor.prepare_new_session(
                session_id=session_id, extra_env=prepared_run.environment,
                inspect_domain="testcase",
            )
            if created_id != session_id or created_cwd != cwd.resolve():
                raise RuntimeError("DSH did not adopt the authorized Session identity")
            prepared_run = replace(prepared_run, domain_evidence=evidence)
        return prepared_run
    except BaseException:
        if grant is not None:
            await _revoke_after_failure(binding.run_id, session_factory)
        raise


async def assert_testcase_host_ready(config: TestcaseHostSettings) -> None:
    """Prove both enabled HTTP surfaces exist before composing an Agent.

    No bearer token or business data is sent by this probe. These private
    surfaces deliberately require authorization, so 403 is an expected signal;
    a missing route (404), outage or server error must abort this run.
    """
    import asyncio
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    endpoint = (config.endpoint or "").rstrip("/")
    def probe() -> None:
        for path in ("/v1/domains/testcase/operations", "/v1/domain-events"):
            request = Request(endpoint + path, data=b"none", method="POST")
            try:
                with urlopen(request, timeout=2) as response:
                    if response.status >= 500:
                        raise RuntimeError("testcase Host surface is unhealthy")
            except HTTPError as error:
                if error.code not in (401, 403):
                    raise RuntimeError("testcase Host surface is not configured") from error
            except OSError as error:
                raise RuntimeError("testcase Host surface is unreachable") from error
    await asyncio.to_thread(probe)


def install_testcase_preload(
    existing: Path, package_path: Path | None = None, *, node_bin: str | None = None,
    enable_web_guard: bool = False,
) -> None:
    """Atomically compose TestCase peers, credentials, and declared Web guard."""
    content = existing.read_text(encoding="utf-8") if existing.exists() else ""
    if _PROVIDER_TOKEN_ENV in content:
        raise RuntimeError("testcase authorization preload is already installed")
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DSH_BIN_DEFAULT

    package = package_path or _PACKAGE_DIRECTORY
    cli_manifest = cli_manifest_for_dsh(DSH_BIN_DEFAULT)
    # Resolve every contract and check duplicates before one final write. A
    # failed peer must not leave a partially trusted script. The Node loader
    # still checks the two credentials at runtime without Python reading them.
    script = install_dsh_domain_preload(
        existing, package, cli_manifest=cli_manifest, node_bin=node_bin, logger=logger,
    )
    updated = content + script
    if enable_web_guard:
        web_package = Path(__file__).resolve().parent.parent / "agents" / "web_mcp"
        updated += install_dsh_domain_preload(
            existing, web_package, cli_manifest=cli_manifest, node_bin=node_bin, logger=logger,
        )
    updated += _TESTCASE_AUTHORIZATION_PRELOAD
    # Rendering may create only this run's outer directory; the execution
    # directory is also a valid target before the first model or tool starts.
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text(updated, encoding="utf-8")


def install_web_guard_preload(
    existing: Path, package_path: Path | None = None, *, node_bin: str | None = None,
) -> None:
    """Install only the Web guard's Host scope adapter, never TestCase tokens."""
    from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import DSH_BIN_DEFAULT

    package = package_path or Path(__file__).resolve().parent.parent / "agents" / "web_mcp"
    script = install_dsh_domain_preload(
        existing, package, cli_manifest=cli_manifest_for_dsh(DSH_BIN_DEFAULT),
        node_bin=node_bin, logger=logger,
    )
    content = existing.read_text(encoding="utf-8") if existing.exists() else ""
    # The resolver detects existing ownership before this single final write.
    # Do not append content+script: that would duplicate the original preload.
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_text(content + script, encoding="utf-8")


_TESTCASE_AUTHORIZATION_PRELOAD = """
const testcaseProviderToken = process.env.TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN;
const testcaseBridgeToken = process.env.TESTLAB_DSH_TESTCASE_BRIDGE_TOKEN;
if (!testcaseProviderToken || !testcaseBridgeToken
    || testcaseProviderToken.length > 4096 || testcaseBridgeToken.length > 4096) {
  throw new Error('trusted testcase authorization is absent');
}
globalThis.__testlabTestcaseAuthorize = operation => {
  if (!['testcase.case.lookup', 'testcase.case.create', 'testcase.case.update'].includes(operation)) {
    throw new Error('unsupported testcase operation');
  }
  return { authorization: 'Bearer ' + testcaseProviderToken };
};
globalThis.__testlabTestcaseBridgeAuthorization = () => testcaseBridgeToken;
"""
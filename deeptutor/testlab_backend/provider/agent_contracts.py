"""Dependency-light DSH asset declarations shared with the testcase Host.

This module deliberately contains no multi-user, browser or LangChain imports.
The full DSH asset builder remains in ``agents.web_mcp.dsh_assets``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, TYPE_CHECKING
import json
import logging
import os
import shutil
import subprocess


class TrustedJsExpression(str):
    """A fixed server-generated expression, never model-provided JavaScript."""


def represent_trusted_js_expression(dumper, value: TrustedJsExpression):
    return dumper.represent_scalar("tag:yaml.org,2002:js", str(value))

if TYPE_CHECKING:
    from deeptutor.testlab_backend.agents._shared.cli_capability import AgentCapabilityView
    from .host_integration import TestcaseHostRun


@dataclass(kw_only=True)
class DshAgentAssets:
    agent_slug: str
    prompt_base_file: Optional[Path]
    prompt_loader: Optional[Callable[[], str]] = None
    biz_mcp_url: Optional[str] = "http://127.0.0.1:8007/mcp"
    biz_mcp_server_name: str = "testlab_biz"
    biz_mcp_timeout_ms: int = 60_000
    biz_mcp_enabled_tools: list[str] = field(default_factory=list)
    biz_mcp_disabled_tools: list[str] = field(default_factory=list)
    skills_dirs: list[Path] = field(default_factory=list)
    memory_label: str = "测试助手"
    memory_ws_root: Optional[Path] = None
    workspace_ws_root: Optional[Path] = None
    extra_mcp_servers: list[dict] = field(default_factory=list)
    extra_patch_lines: list[str] = field(default_factory=list)
    extra_patch_rows: list[dict] = field(default_factory=list)
    enable_playwright_mcp: bool = True
    inherit_mcp_bindings: bool = False
    enable_tool_guards: bool = False
    replace_testcase_crud: bool = False
    shared_cli_apps: bool = False
    kimi_model: Optional[str] = None
    kimi_base_url: Optional[str] = None
    repeat_thresholds: list[int] = field(default_factory=lambda: [3, 5, 8])
    max_calls_per_turn: int = 1000


@dataclass
class PreparedRuntime:
    """The runtime shape consumed by Host preparation, without CLI imports."""
    servers: list[dict]
    env: dict[str, str]
    skills_dirs: list[Path] = field(default_factory=list)
    runtime_context: dict[str, str] = field(default_factory=dict)
    config_signature: str = ""
    capabilities: Optional["AgentCapabilityView"] = field(default=None, repr=False)
    execution_id: str = ""
    execution_root: Optional[Path] = None
    control: object = None
    learning_active: bool = False


_DOMAIN_PEER_CONTRACTS = {
    "@testlab/dsh-domain-testcase": {
        "peerDependencies": {
            "@deepseek-ai/cordis", "@deepseek-ai/dsh-agent",
            "@deepseek-ai/dsh-session", "@deepseek-ai/dsh-session-persistence",
            "@deepseek-ai/dsh-scope", "@deepseek-ai/dsh-session-projection",
            "@deepseek-ai/dsh-skill", "@deepseek-ai/dsh-system-prompt",
            "@deepseek-ai/dsh-tools",
        },
    },
    "@testlab/dsh-web-guard": {
        "peerDependencies": {"@deepseek-ai/dsh-scope"},
    },
    "@testlab/dsh-domain-android": {
        "peerDependencies": {
            "@deepseek-ai/cordis", "@deepseek-ai/dsh-agent",
            "@deepseek-ai/dsh-session", "@deepseek-ai/dsh-session-persistence",
            "@deepseek-ai/dsh-scope", "@deepseek-ai/dsh-session-projection",
            "@deepseek-ai/dsh-skill", "@deepseek-ai/dsh-system-prompt",
            "@deepseek-ai/dsh-tools",
        },
    },
    "@testlab/dsh-domain-perf": {
        "peerDependencies": {
            "@deepseek-ai/cordis", "@deepseek-ai/dsh-agent",
            "@deepseek-ai/dsh-session", "@deepseek-ai/dsh-session-persistence",
            "@deepseek-ai/dsh-scope", "@deepseek-ai/dsh-session-projection",
            "@deepseek-ai/dsh-skill", "@deepseek-ai/dsh-system-prompt",
            "@deepseek-ai/dsh-tools",
        },
    },
    "@testlab/dsh-domain-infra": {
        "peerDependencies": {
            "@deepseek-ai/cordis", "@deepseek-ai/dsh-agent",
            "@deepseek-ai/dsh-session", "@deepseek-ai/dsh-session-persistence",
            "@deepseek-ai/dsh-scope", "@deepseek-ai/dsh-session-projection",
            "@deepseek-ai/dsh-skill", "@deepseek-ai/dsh-system-prompt",
            "@deepseek-ai/dsh-tools",
        },
    },
    "@testlab/dsh-domain-scheduler": {
        "peerDependencies": {
            "@deepseek-ai/cordis", "@deepseek-ai/dsh-agent",
            "@deepseek-ai/dsh-session", "@deepseek-ai/dsh-session-persistence",
            "@deepseek-ai/dsh-scope", "@deepseek-ai/dsh-session-projection",
            "@deepseek-ai/dsh-skill", "@deepseek-ai/dsh-system-prompt",
            "@deepseek-ai/dsh-tools",
        },
    },
    "@testlab/dsh-domain-api": {
        "peerDependencies": {
            "@deepseek-ai/cordis", "@deepseek-ai/dsh-agent",
            "@deepseek-ai/dsh-session", "@deepseek-ai/dsh-session-persistence",
            "@deepseek-ai/dsh-scope", "@deepseek-ai/dsh-session-projection",
            "@deepseek-ai/dsh-skill", "@deepseek-ai/dsh-system-prompt",
            "@deepseek-ai/dsh-tools",
        },
    },
}


def cli_manifest_for_dsh(dsh_bin: Path) -> Path:
    for parent in (dsh_bin.parent, dsh_bin.parent.parent):
        if (parent / "package.json").is_file():
            return parent / "package.json"
    raise RuntimeError("DSH Host cannot locate the pinned CLI manifest")


def _minimal_probe_env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", ""), "SystemRoot": os.environ.get("SystemRoot", "")}


def _bounded_stream(text: str | None, label: str) -> str:
    return (text or "").strip()[:2048] or f"<empty {label}>"


def _log_resolver_failure_diagnostics(interpreter: str, logger: logging.Logger) -> None:
    """Failure-path evidence ladder: diagnostics only, never a retry or recovery.

    The real resolution is not re-attempted. The two trivial probes separate a
    broken Node startup (parent env, handle table, loader state) from resolver
    script I/O, using the same minimal env so results stay comparable.
    """
    logger.error(
        "DSH peer resolver environment: TESTLAB_DSH_NODE_BIN=%s PATH=%s",
        os.environ.get("TESTLAB_DSH_NODE_BIN") or "<unset>",
        os.environ.get("PATH", "")[:2048],
    )
    try:
        import psutil

        current = psutil.Process()
        parent = current.parent()
        logger.error(
            "DSH peer resolver worker state: handles=%s rss_mb=%s children=%s "
            "ppid=%s parent=%s cwd=%s console=%s",
            current.num_handles(), current.memory_info().rss // 1048576,
            len(current.children()),
            parent.pid if parent else None,
            parent.name() if parent else None,
            os.getcwd(),
            bool(os.environ.get("SystemDrive")),
        )
    except Exception:
        logger.error("DSH peer resolver worker state unavailable (psutil)")
    import time

    which_node = shutil.which("node") or ""
    comspec = os.environ.get("ComSpec") or "C:\\WINDOWS\\system32\\cmd.exe"
    # fs pipes are implicated by the only context in which spawning fails.
    # stdio=None inherits the worker's own redirected descriptors (log file /
    # NUL) and tells inheritable-pipe creation apart from plain CreateProcess.
    ladder = (
        ("cmd-echo-pipes", [comspec, "/c", "echo ok"], None, True),
        ("path-node22-version-pipes", [which_node, "--version"], None, True),
        ("version-inherit-stdio", [interpreter, "--version"], None, False),
        ("version-stdout-pipe-only", [interpreter, "--version"], None, "stdout-only"),
        ("version-both-pipes", [interpreter, "--version"], None, True),
        ("version-minimal-env-pipes", [interpreter, "--version"], _minimal_probe_env(), True),
    )
    for label, argv, probe_env, capture in ladder:
        if not argv[0]:
            logger.error("DSH peer resolver ladder %s skipped: interpreter unresolved", label)
            continue
        pipes = {"text": True, "encoding": "utf-8", "capture_output": True} \
            if capture is True else (
                {"text": True, "encoding": "utf-8", "stdout": subprocess.PIPE}
                if capture == "stdout-only" else {})
        started = time.monotonic()
        try:
            step = subprocess.run(argv, check=False, timeout=15, env=probe_env, **pipes)
        except Exception as error:
            logger.error("DSH peer resolver ladder %s could not run with %s after %.0fms: %r",
                         label, argv[0], (time.monotonic() - started) * 1000, error)
            continue
        elapsed_ms = (time.monotonic() - started) * 1000
        logger.error(
            "DSH peer resolver ladder %s with %s (exit=%s, %.0fms): stderr=%s; stdout=%s",
            label, argv[0], step.returncode, elapsed_ms,
            _bounded_stream(getattr(step, "stderr", None), "stderr"),
            _bounded_stream(getattr(step, "stdout", None), "stdout"),
        )


def install_dsh_domain_preload(
    existing: Path, package_path: Path, *, cli_manifest: Path,
    node_bin: str | None = None, logger: logging.Logger | None = None,
) -> str:
    """Resolve one declared domain against the real CLI's immutable peer graph.

    Only direct ESM imports from first-party source files are remapped. Plugin
    devDependencies prove a precise installation/version but never become the
    runtime Host implementation. No authorization or domain tools are installed.
    """
    logger = logger or logging.getLogger(__name__)
    package_path = package_path.resolve()
    manifest = json.loads((package_path / "package.json").read_text(encoding="utf-8"))
    identity = manifest.get("name")
    expected = manifest.get("engines", {}).get("dsh")
    contract = _DOMAIN_PEER_CONTRACTS.get(identity)
    if contract is None or not expected:
        raise RuntimeError("DSH domain package must declare a trusted version-sensitive identity")
    if any(key not in manifest for key in ("exports", "main", "peerDependencies")):
        raise RuntimeError("DSH domain package has an incomplete public contract")
    peer_declarations = manifest.get("peerDependencies")
    if not isinstance(peer_declarations, dict):
        raise RuntimeError("DSH domain peer dependencies must be an object")
    peers = {
        name: version for name, version in peer_declarations.items()
        if name.startswith("@deepseek-ai/")
    }
    if set(peers) != contract["peerDependencies"] or len(peers) != len(peer_declarations):
        raise RuntimeError("DSH domain has an unexpected Host peer contract")
    if len(manifest.get("exports", {})) < 1 or not isinstance(manifest.get("exports"), dict):
        raise RuntimeError("DSH domain must declare its stable public package entry")
    if json.loads(cli_manifest.read_text(encoding="utf-8")).get("version") != expected:
        raise RuntimeError("DSH plugin and pinned CLI versions differ")
    # Public node:module resolution is version-sensitive. Do not modify or patch
    # any vendored DSH source; the two importers are selected independently.
    resolve_peers = r"""
const { createRequire } = require('node:module')
const { readFileSync } = require('node:fs')
const { dirname, isAbsolute, relative, resolve, sep } = require('node:path')
const { fileURLToPath, pathToFileURL } = require('node:url')
const inside = (root, file) => {
  const path = relative(root, file)
  return path === '' || (path !== '..' && !path.startsWith('..' + sep) && !isAbsolute(path))
}
const declarationOf = (file, name) => {
  const value = JSON.parse(readFileSync(file, 'utf8'))
  if (value.name !== name || typeof value.version !== 'string' || !value.version) {
    throw new Error('DSH resolved package has the wrong package identity: ' + name)
  }
  return value
}
const ownedPeer = (candidate, name) => {
  const paths = Array.from(new Set([dirname(candidate.manifest), ...candidate.require.resolve.paths(name) || []].filter(path => {
    const pattern = resolve(path, '__placeholder__')
    return inside(candidate.root, pattern)
  })))
  const host = candidate.require.resolve(name + '/package.json', { paths })
  const entry = candidate.require.resolve(name, { paths })
  if (!inside(dirname(host), entry)) {
    throw new Error('DSH peer entry escaped its resolved package: ' + name)
  }
  return { host, entry }
}
const cliManifest = createRequire(process.argv[1]).resolve('./package.json')
const cli = createRequire(cliManifest)
const plugin = createRequire(process.argv[2])
const pluginRoot = fileURLToPath(process.argv[2])
const agentManifest = cli.resolve('@deepseek-ai/dsh-agent-loop/package.json')
const bootManifest = cli.resolve('@deepseek-ai/dsh-app-boot/package.json')
const hostRoot = (first, second) => {
  while (!inside(first, second)) {
    const parent = dirname(first)
    if (parent === first) throw new Error('DSH Host packages do not share a trust root')
    first = parent
  }
  return first
}
const root = hostRoot(dirname(agentManifest), dirname(bootManifest))
const owners = [
  { id: 'agent-loop', root, manifest: agentManifest, require: createRequire(agentManifest) },
  { id: 'app-boot', root, manifest: bootManifest, require: createRequire(bootManifest) },
  { id: 'cli', manifest: cliManifest, require: cli },
]
const peers = JSON.parse(process.argv[3])
const resolved = {}
for (const name of Object.keys(peers)) {
  const expectedVersion = peers[name]
  if (typeof expectedVersion !== 'string' || !expectedVersion) {
    throw new Error('DSH peer requires an exact supported version: ' + name)
  }
  let own
  try {
    own = plugin.resolve(name + '/package.json', {
      paths: [resolve(process.cwd(), pluginRoot)],
    })
    if (!inside(resolve(pluginRoot, 'node_modules'), resolve(own))) {
      throw new Error('DSH peer is absent from the plugin installation: ' + name)
    }
  } catch (error) {
    if (error.code !== 'MODULE_NOT_FOUND') throw error
    throw new Error('DSH peer is absent from the plugin installation: ' + name)
  }
  resolved[name] = { host: null, own: declarationOf(own, name).version }
  let selected
  for (const candidate of owners) {
    const declaration = JSON.parse(readFileSync(candidate.manifest, 'utf8'))
    if (declaration.peerDependencies?.[name] === undefined) continue
    let host
    let entry
    try { ({ host, entry } = ownedPeer(candidate, name)) } catch (error) {
      if (error.code !== 'MODULE_NOT_FOUND') throw error
      throw new Error('DSH peer is absent from its declared ' + candidate.id + ' graph: ' + name)
    }
    const version = declarationOf(host, name).version
    if (version !== expectedVersion) throw new Error('DSH Host peer has an incompatible version: ' + name)
    selected = {
      protocol: 'testlab.peer-resolution.v1', peer: name, host: version,
      own: resolved[name].own, owner: candidate.id, entry: pathToFileURL(entry).href,
    }
    break
  }
  if (selected === undefined) {
    const declaration = JSON.parse(readFileSync(cliManifest, 'utf8'))
    if (declaration.peerDependencies?.[name] === undefined
        && declaration.dependencies?.[name] === undefined) {
      throw new Error('DSH peer has no declared Host owner in the CLI graph: ' + name)
    }
    try {
      const host = cli.resolve(name + '/package.json')
      const entry = cli.resolve(name)
      if (!inside(dirname(host), entry)) {
        throw new Error('DSH peer entry escaped its resolved CLI package: ' + name)
      }
      const version = declarationOf(host, name).version
      if (version !== expectedVersion) throw new Error('DSH CLI peer has an incompatible version: ' + name)
      selected = {
        protocol: 'testlab.peer-resolution.v1', peer: name, host: version,
        own: resolved[name].own, owner: 'cli', entry: pathToFileURL(entry).href,
      }
    } catch (error) {
      if (error.code !== 'MODULE_NOT_FOUND') throw error
      throw new Error('DSH peer is absent from the CLI graph: ' + name)
    }
  }
  resolved[name] = selected
}
process.stdout.write(JSON.stringify(resolved))
"""
    interpreter = (
        node_bin
        or os.environ.get("TESTLAB_DSH_NODE_BIN")
        or shutil.which("node")
        or "node"
    )
    try:
        probe = subprocess.run([
            interpreter, "--eval", resolve_peers,
            cli_manifest.resolve().as_uri(), package_path.as_uri() + "/", json.dumps(peers),
        ], text=True, encoding="utf-8", capture_output=True, check=False, timeout=30,
            env=_minimal_probe_env())
    except subprocess.TimeoutExpired as error:
        detail = str(error.stderr or "<empty stderr>")[:2048]
        logger.error(
            "DSH peer resolution timed out with %s after 30 seconds: %s",
            interpreter, detail,
        )
        raise RuntimeError("DSH peer resolver child process timed out after 30 seconds") from error
    except OSError as error:
        raise RuntimeError("DSH peer resolution requires the configured Node interpreter") from error
    if probe.returncode != 0:
        stderr = _bounded_stream(probe.stderr, "stderr")
        stdout = _bounded_stream(probe.stdout, "stdout")
        logger.error(
            "DSH peer resolution child failed with %s (exit=%s): stderr=%s; stdout=%s",
            interpreter, probe.returncode, stderr, stdout,
        )
        _log_resolver_failure_diagnostics(interpreter, logger)
        reason = ""
        for line in (probe.stderr or "").splitlines():
            if "Error:" in line:
                reason = line.strip()[:300]
                break
        if not reason:
            reason = (probe.stderr or "").strip().splitlines()[-1][:300] \
                if (probe.stderr or "").strip() else ""
        raise RuntimeError(
            f"DSH peer resolver child process failed (exit={probe.returncode})"
            + (f": {reason}" if reason else "")
            + "; see worker logs for bounded process diagnostics"
        )
    try:
        resolved_peers = json.loads(probe.stdout)
    except (json.JSONDecodeError, TypeError) as error:
        raise ValueError("DSH peer resolution returned invalid protocol metadata") from error
    fields = {"protocol", "peer", "host", "own", "owner", "entry"}
    if not isinstance(resolved_peers, dict) or set(resolved_peers) != set(peers):
        raise ValueError("DSH peer resolution omitted a peer or returned an unknown peer")
    for name, versions in resolved_peers.items():
        if (
            not isinstance(versions, dict) or set(versions) != fields
            or versions["protocol"] != "testlab.peer-resolution.v1"
            or versions["peer"] != name
            or any(not isinstance(versions[key], str) or not versions[key] for key in ("host", "own"))
            or versions["owner"] not in {"agent-loop", "app-boot", "cli"}
            or not isinstance(versions["entry"], str)
            or not versions["entry"].startswith("file:")
            or not name.startswith("@deepseek-ai/")
            or name[len("@deepseek-ai/"):].count("/")
            or "\\" in name
        ):
            raise ValueError(f"DSH peer resolution returned an invalid record for {name}")
        if versions["host"] != versions["own"] or versions["host"] != peers[name]:
            raise RuntimeError(f"DSH Host and plugin peer versions differ for {name}")
    marker = {
        "@testlab/dsh-domain-testcase": "testcase",
        "@testlab/dsh-web-guard": "web",
        "@testlab/dsh-domain-api": "api",
        "@testlab/dsh-domain-android": "android",
        "@testlab/dsh-domain-infra": "infra",
        "@testlab/dsh-domain-perf": "perf",
        "@testlab/dsh-domain-scheduler": "scheduler",
    }[identity] + "PeerURLs"
    content = existing.read_text(encoding="utf-8") if existing.exists() else ""
    if f"const {marker} =" in content:
        raise RuntimeError(f"DSH {identity} preload is already installed")
    return f"""
const {{ registerHooks: registerDshHooks_{marker} }} = require('node:module');
const {{ resolve: resolveDshPath_{marker} }} = require('node:path');
const {{ fileURLToPath: fileURLToPath_{marker} }} = require('node:url');
const {marker} = new Map({json.dumps(
    [[name, versions["entry"]] for name, versions in sorted(resolved_peers.items())],
)});
const {marker}PackageURL = {json.dumps(package_path.as_uri())} + '/';
const {marker}NormalizeSource = (url) => {{
  if (typeof url !== 'string' || !url.startsWith('file:')) return undefined;
  const file = resolveDshPath_{marker}(fileURLToPath_{marker}(url));
  // Windows file URL path casing varies with the loader's entry URL. Compare
  // normalized absolute file paths, never the whole plugin directory prefix.
  return process.platform === 'win32' ? file.toLowerCase() : file;
}};
const {marker}SourceFiles = new Set(['dsh_tool_guard.js', 'dsh_tool_policy.mjs']
  .map(name => {marker}NormalizeSource(new URL(name, {marker}PackageURL).href)));
// The preflight and runtime hook share one immutable resolution mapping.
// Web peers are remapped only from these two first-party Host source files.
registerDshHooks_{marker}({{
  resolve(specifier, context, nextResolve) {{
    if (!{marker}.has(specifier)) return nextResolve(specifier, context);
    if ({str(marker == "webPeerURLs").lower()}) {{
      if (!{marker}SourceFiles.has({marker}NormalizeSource(context.parentURL))) {{
        return nextResolve(specifier, context);
      }}
    }} else if (typeof context.parentURL !== 'string'
        || !context.parentURL.startsWith({marker}PackageURL)
        || context.parentURL.includes('/node_modules/')) return nextResolve(specifier, context);
    return {{ url: {marker}.get(specifier), shortCircuit: true }};
  }},
}});
"""


__all__ = ["DshAgentAssets", "PreparedRuntime", "TrustedJsExpression",
           "represent_trusted_js_expression", "cli_manifest_for_dsh",
           "install_dsh_domain_preload"]

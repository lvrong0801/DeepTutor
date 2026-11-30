"""Real DSH composition: no HTTP LLM, production site or shared browser."""

import asyncio
import json
import os
import re
import subprocess
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from deeptutor.testlab_backend.agents.web_mcp import dsh_driver_generic
from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import render_patch_yml_for_assets
from deeptutor.testlab_backend.agents.web_mcp.dsh_executor import _load_dsh_rows
from deeptutor.testlab_backend.provider.agent_contracts import PreparedRuntime
from deeptutor.testlab_backend.provider.contracts import RuntimeBinding
from deeptutor.testlab_backend.provider.host_integration import (
    TestcaseHostRun, _AuthorizationDumper, _create_only_rows,
)


REPO = Path(__file__).resolve().parents[4]
WEB = REPO / "deeptutor/testlab_backend/agents/web_mcp"
TESTCASE = REPO / "deeptutor/testlab_backend/dsh_plugins/domains/testcase"
FACTORY = WEB / "dsh_session_factory.mjs"
CLI = REPO / "vendor/deepseek-harness/apps/cli/lib/bin.js"
NODE = "D:/Node.js/node.exe"
UNUSED_MODEL = {
    "llm_model": "offline-unused", "llm_api_base": "http://192.0.2.1:1/v1",
    "llm_api_key": "offline-unused-credential",
}


def run_create_session(patch, preload, home, cwd, session_id, extra_env=None):
    # Invoke the same public Session factory as the production TestCase Host.
    return subprocess.run([
        NODE, "--require", str(preload), str(FACTORY), json.dumps({
            "dshHome": str(home), "patch": str(patch), "cliBin": str(CLI),
            "newSessionId": session_id, "inspectDomain": "testcase",
        }, separators=(",", ":")),
    ], cwd=cwd, env={**os.environ, **(extra_env or {})},
        capture_output=True, text=True, encoding="utf-8", check=False, timeout=120)


PLAYWRIGHT = os.environ.get("TESTLAB_DSH_TEST_PLAYWRIGHT_CLI")
CHROME = os.environ.get("TESTLAB_DSH_TEST_CHROME")


def test_real_web_agentloop_drives_isolated_chromium_and_guard(tmp_path):
    """Script-driven model; real public AgentLoop, MCP and isolated Chromium."""
    from deeptutor.testlab_backend.agents.web_mcp.dsh_assets import (
        DshRunControl, _isolate_server_environments,
    )
    from deeptutor.testlab_backend.provider.host_integration import install_web_guard_preload
    import yaml

    import pytest
    from urllib.parse import quote

    playwright = PLAYWRIGHT or (
        Path(os.environ["LOCALAPPDATA"]) / "npm-cache/_npx/9833c18b2d85bc59"
        / "node_modules/@playwright/mcp/cli.js"
    )
    chrome = CHROME or "C:/Program Files/Google/Chrome/Application/chrome.exe"
    for path in (Path(NODE), playwright, Path(chrome), CLI):
        if not path.is_file():
            pytest.fail(f"real browser prerequisite is missing: {path}")
    version = subprocess.run([
        NODE, str(playwright), "--version",
    ], capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
    assert version.returncode == 0, version.stderr[-4000:]
    assert version.stdout.strip() == "Version 0.0.85"

    session_id = f"session-{uuid4()}"
    assets = replace(
        dsh_driver_generic._build_assets_for("web_agent"),
        prompt_base_file=None, prompt_loader=lambda: "Isolated browser regression.",
        biz_mcp_url=None, extra_mcp_servers=[], memory_ws_root=None,
        enable_playwright_mcp=True, enable_tool_guards=True,
    )
    output_dir = tmp_path / "browser-output"
    output_dir.mkdir()
    args = [
        str(playwright), "--headless", "--isolated", "--browser", "chrome",
        "--executable-path", chrome, "--no-sandbox",
        "--output-dir", str(output_dir), "--image-responses", "omit",
        "--file-paths", "absolute",
    ]
    server = {
        "name": "playwright", "command": NODE, "transport": "stdio", "args": args,
        "cwd": str(tmp_path), "timeout_ms": 30000, "_runtime_env": {},
        "enabled_tools": ["browser_navigate", "browser_snapshot", "browser_type", "browser_click"],
    }
    environment, _ = _isolate_server_environments([server], execution_root=tmp_path)
    prepared = PreparedRuntime(
        [server], environment, execution_id="web-agentloop", execution_root=tmp_path,
        control=DshRunControl(origin="isolated-test", learning_enabled=False),
    )
    rendered = asyncio.run(render_patch_yml_for_assets(
        assets, "browser-agentloop", model_override=UNUSED_MODEL, prepared=prepared,
    ))
    rows = _load_dsh_rows(rendered)
    # The public AgentLoop test owns its lifecycle, not the one-shot CLI runner.
    rows.extend([{"id": "headless-startup", "disabled": True},
                 {"id": "headless-runner", "disabled": True},
                 {"id": "sandbox-policy", "inject": []}])
    guard = [item for row in rows for item in row.get("insert", [])
             if item.get("id") == "testlab-tool-guard"]
    assert len(guard) == 1
    assert guard[0]["config"] == {"maxCallsPerTurn": 1000}
    guard[0]["name"] = (WEB / "dsh_tool_guard.js").as_uri()
    # This public create() call chooses the exact new Session before composition.
    guard[0]["config"]["sessionId"] = session_id
    for row in rows:
        if row.get("id") == "llm-pi-ai":
            # Keep the production default model selection but remove its real provider.
            row.clear()
            row.update({"id": "llm-pi-ai", "disabled": True})
        for plugin in row.get("insert", []):
            if plugin.get("id") == "mcp-playwright":
                plugin["config"]["failOnStartupError"] = True
    page = "data:text/html," + quote(
        "<title>Isolated browser form</title><label for='note'>Note</label>"
        "<input id='note' aria-label='Note' /><button id='confirm' "
        "onclick=\"document.getElementById('out').textContent='confirmed: '"
        "+document.getElementById('note').value\">Confirm</button><output id='out'></output>",
        safe="",
    )
    (tmp_path / "browser-script-model.mjs").write_text(r"""
import assert from 'node:assert/strict'
import { appendFileSync, readFileSync } from 'node:fs'
import { relative, resolve, sep } from 'node:path'

export const textOf = (message) => (message.content || [])
  .filter(block => block.type === 'text').map(block => block.text).join('\n')

export function browserText(result, config) {
  const text = textOf(result)
  return text.replace(/- \[Snapshot\]\(([^\r\n)]+)\)/g, (_, reference) => {
    const file = resolve(config.outputDir, reference)
    const inside = relative(config.outputDir, file)
    assert.ok(inside && !inside.startsWith('..' + sep) && inside !== '..' && inside !== '',
      'snapshot escaped isolated browser output directory')
    return readFileSync(file, 'utf8')
  })
}

function snapshotRef(snapshot, role, name) {
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const pattern = new RegExp(`(?:^|\\n)\\s*-?\\s*${role}(?:\\s+"[^"]*${escaped}[^"]*")?[^\\n]*?\\[ref=(e\\d+)\\]`, 'i')
  const match = pattern.exec(snapshot)
  assert.ok(match, `missing ${role} ${name} in real snapshot:\n${snapshot}`)
  return match[1]
}

export function installBrowserModel(agent, LlmAdapter, config) {
  const state = { requests: [], completed: false }
  const record = (value) => appendFileSync(config.log, JSON.stringify(value) + '\n', 'utf8')
  class Adapter extends LlmAdapter {
    resolveModel(provider, model) {
      return Promise.resolve({ provider, id: model, name: model, inputModalities: ['text'] })
    }
    async *stream(options) {
      assert.equal(options.provider, 'kimi-gw')
      assert.equal(options.model, 'offline-unused')
      assert.equal(options.sessionId, agent.session.id)
      const results = options.messages.filter(message => message.role === 'tool')
      for (const message of results) {
        record({ kind: 'model-input', callId: String(message.toolCallId),
          isError: message.isError === true, text: textOf(message) })
      }
      const index = state.requests.length + 1
      const latest = results.at(-1)
      let name = 'mcp__playwright__browser_navigate'
      let args = { url: config.page }
      if (index === 1) {
        assert.equal(latest, undefined)
      } else {
        assert.ok(latest, `model request ${index} has no previous tool result`)
        const result = browserText(latest, config)
        if (index === 2) {
          assert.equal(latest.isError === true, false, result)
          assert.match(result, /Isolated browser form/)
          name = 'mcp__playwright__browser_type'
          args = { element: 'Note textbox', target: snapshotRef(result, 'textbox', 'Note'), text: 'harness browser proof' }
        } else if (index === 3) {
          assert.equal(latest.isError === true, false, result)
          assert.match(result, /harness browser proof/)
          name = 'mcp__playwright__browser_snapshot'
          args = {}
        } else if (index === 4) {
          assert.equal(latest.isError === true, false, result)
          assert.match(result, /textbox[^]*harness browser proof/i)
          name = 'mcp__playwright__browser_click'
          args = { element: 'Confirm button', target: snapshotRef(result, 'button', 'Confirm') }
        } else if (index === 5) {
          assert.equal(latest.isError === true, false, result)
          assert.match(result, /confirmed:\s*harness browser proof/i)
          name = 'mcp__playwright__browser_close'
          args = {}
        } else if (index === 6) {
          assert.equal(latest.isError, true, result)
          assert.match(result, /UNKNOWN_TOOL/)
        } else if (index === 7) {
          assert.equal(latest.isError, true, result)
          assert.match(result, /系统拦截：.*以完全相同参数调用 2 次/)
        } else {
          assert.fail(`unplanned model request ${index}`)
        }
      }
      state.requests.push({ index, callId: `browser-call-${index}`, name, args })
      record({ kind: 'model-request', ...state.requests.at(-1),
        provider: options.provider, model: options.model,
        toolCatalog: (options.tools || []).map(tool => tool.name)
          .filter(toolName => toolName.startsWith('mcp__playwright__')) })
      if (index === 7) {
        assert.equal(results.length, 6)
        state.completed = true
        yield { type: 'block-start', index: 0, blockType: 'text' }
        yield { type: 'text-delta', index: 0, text: 'BROWSER_AGENTLOOP_OK' }
        yield { type: 'block-end', index: 0, block: { type: 'text', text: 'BROWSER_AGENTLOOP_OK' } }
        yield { type: 'finish', reason: { kind: 'stop' } }
        return
      }
      yield { type: 'block-start', index: 0, blockType: 'tool-call' }
      yield { type: 'block-end', index: 0, block: {
        type: 'tool-call', id: `browser-call-${index}`, name, arguments: JSON.stringify(args),
      } }
      yield { type: 'finish', reason: { kind: 'tool-calls' } }
    }
  }
  agent.ctx.llm.registerAdapter(['kimi-gw'], new Adapter())
  return state
}
""", encoding="utf-8")
    (tmp_path / "browser-evidence-plugin.mjs").write_text(r"""
import assert from 'node:assert/strict'
import { appendFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'
const cliRequire = createRequire('CLI_URL')
const loopRequire = createRequire(cliRequire.resolve('@deepseek-ai/dsh-agent-loop/package.json'))
const entry = (request, name) => pathToFileURL(request.resolve(name)).href
const { default: z } = await import(entry(cliRequire, '@deepseek-ai/schemastery'))
const { LlmAdapter } = await import(entry(loopRequire, '@deepseek-ai/dsh-llm'))
const { scopeOf } = await import(entry(loopRequire, '@deepseek-ai/dsh-scope'))
const { installBrowserModel, browserText, textOf } = await import('SCRIPT_MODEL_URL')
const observedTools = new WeakSet()
const lifecycle = Promise.withResolvers()
let rootContext

export const name = 'isolated-browser-evidence'
export const inject = { llm: { required: true }, agents: { required: true }, tools: { required: true } }
export const Config = z.object({
  log: z.string(), page: z.string(), sessionId: z.string(), outputDir: z.string(),
})
export function apply(ctx, config) {
  rootContext = ctx
  const record = (value) => appendFileSync(config.log, JSON.stringify(value) + '\n', 'utf8')
  record({ kind: 'plugin-applied', sessionId: config.sessionId })
  ctx.provide('browserEvidenceLifecycle', { done: lifecycle.promise })
  const states = new WeakMap()
  ctx.on('agent/created', async ({ agent }) => {
    assert.equal(String(agent.id), config.sessionId)
    assert.ok(states.has(agent), 'public setup did not install scripted model')
    const selection = { provider: 'kimi-gw', model: 'offline-unused' }
    const signal = new AbortController().signal
    const first = await ctx.tools.resolve({ agent, modelSelection: selection, signal })
    const second = await ctx.tools.resolve({ agent, modelSelection: selection, signal })
    try {
      const namesBeforeDisposal = ctx.tools.schemas(agent, first).map(tool => tool.name)
      for (const name of ['mcp__playwright__browser_navigate', 'mcp__playwright__browser_type',
        'mcp__playwright__browser_snapshot', 'mcp__playwright__browser_click',
        'mcp__playwright__browser_close']) {
        const definition = ctx.tools.get(name)
        assert.ok(definition, `real MCP raw listing is not registered: ${name}`)
        if (observedTools.has(definition)) continue
        observedTools.add(definition)
        const allowed = name !== 'mcp__playwright__browser_close'
        assert.equal(first.view(agent).has(name), allowed, `first tool resolution: ${name}`)
        assert.equal(second.view(agent).has(name), allowed, `second tool resolution: ${name}`)
        assert.equal(ctx.tools.executable(name, agent, first) !== undefined, allowed,
          `execution resolution must fail closed for a disabled MCP tool: ${name}`)
        record({ kind: 'tool-filter', name, first: first.view(agent).has(name),
          second: second.view(agent).has(name), executable: allowed })
      }
      assert.equal(second.view(agent).has('mcp__playwright__browser_close'), false)
      record({ kind: 'tool-catalog', names: namesBeforeDisposal })
    } finally {
      first.dispose()
      second.dispose()
    }
    assert.equal(first.view(agent).size, 0, 'disposed tool resolution must fail closed')
    assert.equal(second.view(agent).size, 0, 'disposed tool resolution must fail closed')
    record({ kind: 'tool-resolution-disposed', remaining: [...first.view(agent).keys()] })
  })
  ctx.on('agent/disposed', ({ agent }) => {
    if (String(agent.id) === config.sessionId) {
      record({ kind: 'agent-disposed', sessionId: String(agent.id), completed: states.get(agent)?.completed })
    }
  })
  ctx.provide('browserEvidence', (agent) => {
    assert.equal(String(agent.id), config.sessionId)
    assert.equal(scopeOf(agent.ctx), agent)
    const state = installBrowserModel(agent, LlmAdapter, config)
    states.set(agent, state)
    agent.ctx.on('tools/pre-execute', function (exec, next) {
      if (exec.agent !== agent || exec.parent !== undefined) return next()
      assert.equal(scopeOf(exec.agent.ctx), exec.agent)
      record({ kind: 'admission', callId: String(exec.callId), name: exec.name, args: exec.arguments })
      return next()
    }, { global: true })
    agent.ctx.on('tools/execute', async function (exec, next) {
      if (exec.agent !== agent || exec.parent !== undefined) return next()
      assert.equal(scopeOf(exec.agent.ctx), exec.agent)
      record({ kind: 'dispatch-start', callId: String(exec.callId), name: exec.name, args: exec.arguments })
      const result = await next()
      record({ kind: 'dispatch-result', callId: String(exec.callId), name: exec.name,
        isError: result.isError === true, text: browserText(result, config) })
      return result
    }, { global: true })
    agent.ctx.on('tools/result', (exec, result) => {
      if (exec.agent !== agent || exec.parent !== undefined) return
      record({ kind: 'tool-result', callId: String(exec.callId), name: exec.name,
        isError: result.isError === true, text: browserText(result, config),
        error: result.error?.message })
    }, { global: true })
  })
  ctx.effect(() => async () => {
    record({ kind: 'plugin-disposed' })
    lifecycle.resolve('disposed')
  }, 'isolated-browser-evidence.cleanup')
}
""".replace("SCRIPT_MODEL_URL", (tmp_path / "browser-script-model.mjs").as_uri())
        .replace("CLI_URL", CLI.as_uri()), encoding="utf-8")
    rows.append({"insert": [{
        "name": (tmp_path / "browser-evidence-plugin.mjs").as_uri(),
        "config": {"log": str(tmp_path / "browser-audit.jsonl"), "page": page,
                   "sessionId": session_id, "outputDir": str(output_dir)},
    }]})
    rendered.write_text(yaml.dump(rows, Dumper=_AuthorizationDumper, allow_unicode=True), encoding="utf-8")
    preload = rendered.with_name("mcp-env.cjs")
    original_preload = preload.read_text(encoding="utf-8")
    install_web_guard_preload(preload, node_bin=NODE)
    assert preload.read_text(encoding="utf-8").startswith(original_preload)
    (tmp_path / "browser-agentloop-driver.mjs").write_text(r"""
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'
import { dirname, join } from 'node:path'
const config = JSON.parse(process.argv[2])
const req = createRequire(pathToFileURL(config.cli))
const load = async (name) => {
  const anchor = name.startsWith('@deepseek-ai/dsh/') || name === '@deepseek-ai/dsh-session/types'
    ? req : createRequire(join(dirname(req.resolve('@deepseek-ai/dsh-app-boot/package.json')), 'noop.cjs'))
  return import(pathToFileURL(anchor.resolve(name)).href)
}
const { runProfile } = await load('@deepseek-ai/dsh/profile-boot')
const { loadLayeredEnv } = await load('@deepseek-ai/dsh-app-boot')
const { SessionId } = await load('@deepseek-ai/dsh-session/types')
const { createUserMessage } = await load('@deepseek-ai/dsh-llm')
const publicApi = { runProfile, createUserMessage, SessionId }
import { appendFileSync, writeFileSync } from 'node:fs'
const mark = (phase, detail = '') => appendFileSync(config.lifecycle,
  JSON.stringify({ phase, detail, time: Date.now() }) + '\n', 'utf8')
process.on('beforeExit', code => mark('node-before-exit', code))
process.on('uncaughtExceptionMonitor', error => mark('uncaught-exception', error.stack ?? String(error)))
process.on('unhandledRejection', error => mark('unhandled-rejection', error?.stack ?? String(error)))
const withDeadline = (promise, label, milliseconds = 30000) => {
  let timer
  mark(label + ':start')
  return Promise.race([Promise.resolve(promise), new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`Timed out: ${label}`)), milliseconds)
  })]).finally(() => {
    clearTimeout(timer)
    mark(label + ':end')
  })
}
for (const key of Object.keys(process.env)) if (key.toUpperCase().includes('PROXY')) delete process.env[key]
process.env.DSH_HOME = config.home
let running, handle
try {
  running = await withDeadline(publicApi.runProfile({
    environment: loadLayeredEnv('dsh'), profile: 'headless', patchFiles: [config.patch], args: [],
  }), 'runProfile')
  const { ctx } = running
  for (const name of ['agent/created', 'agent/disposed', 'session/flushed', 'session/disposed']) {
    ctx.on(name, (...args) => mark('event:' + name,
      args.map(value => typeof value === 'object' ? String(value?.id ?? value?.agent?.id ?? '') : typeof value)), { global: true })
  }
  await withDeadline(ctx.get('loader')?.await(), 'plugin loader')
  const browserEvidence = ctx.get('browserEvidence')
  assert.equal(typeof browserEvidence, 'function', 'browser evidence plugin must be active')
  assert.equal(publicApi.createUserMessage, createUserMessage)
  handle = await withDeadline(ctx.agents.create({
    sessionId: publicApi.SessionId(config.sessionId), meta: { cwd: process.cwd() },
    agentOptions: { ...ctx.agentDefaultModel.currentSelection() },
    setup: (agentCtx, agent) => browserEvidence(agent),
  }), 'agents.create')
  try {
    handle.agent.ctx.on('agent/turn-stopping', () => console.log('EVENT turn-stopping'))
    handle.agent.ctx.on('agent/error', (event) => console.log('EVENT agent-error', JSON.stringify(event)))
    handle.agent.followup(publicApi.createUserMessage({
      content: [{ type: 'text', text: 'Run the isolated browser form regression.' }], source: { kind: 'user' },
    }))
    await withDeadline(handle.agent.whenIdle(), 'AgentLoop idle')
    assert.equal(handle.agent.status, 'idle')
    const events = handle.agent.session.snapshotEvents()
    assert.equal(events.at(-1)?.type, 'turn/end')
    assert.equal(events.at(-1).data.reason.kind, 'completed', JSON.stringify(events.at(-1)))
    assert.equal(await withDeadline(ctx.sessions.flush(handle.agent.session), 'Session flush'), true)
    writeFileSync(config.evidence, JSON.stringify({
      sessionId: String(handle.agent.session.id), status: handle.agent.status,
      publicApi: ['runProfile', 'agents.create', 'followup', 'whenIdle'], events,
    }))
  } finally { await withDeadline(handle.dispose(), 'Agent dispose') }
  await withDeadline(running.shutdown.shutdown(0), 'Root shutdown', 15000)
  running = undefined
  process.stdout.write('REAL_BROWSER_AGENTLOOP_COMPLETE\n')
} catch (error) {
  try {
    if (handle) await withDeadline(handle.dispose(), 'Failure Agent dispose')
    if (running) await withDeadline(running.shutdown.shutdown(1), 'Failure Root shutdown')
    if (running?.ctx.get('browserEvidenceLifecycle')) {
      await withDeadline(running.ctx.get('browserEvidenceLifecycle').done, 'Failure plugin disposal')
    }
  } catch (cleanupError) {
    mark('cleanup-failed', cleanupError.stack ?? String(cleanupError))
  }
  throw error
}
""", encoding="utf-8")
    environment = {
        **os.environ, **prepared.env,
        "DSH_TELEMETRY_DISABLED": "1", "NO_COLOR": "1",
    }
    result = subprocess.run([
        NODE, "--import", preload.as_uri(),
        str(tmp_path / "browser-agentloop-driver.mjs"), json.dumps({
            "cli": str(CLI), "home": str(tmp_path / "home"), "patch": str(rendered),
            "sessionId": session_id, "evidence": str(tmp_path / "browser-evidence.json"),
            "lifecycle": str(tmp_path / "browser-lifecycle.jsonl"),
        }),
    ], cwd=tmp_path, env=environment, capture_output=True, text=True,
        encoding="utf-8", timeout=180, check=False)
    assert result.returncode == 0, (
        result.stdout[-12000:] + "\nSTDERR:\n" + result.stderr[-16000:]
        + "\nLIFECYCLE:\n" + (tmp_path / "browser-lifecycle.jsonl").read_text(encoding="utf-8")
    )

    evidence = json.loads((tmp_path / "browser-evidence.json").read_text(encoding="utf-8"))
    audit = [json.loads(line) for line in (
        tmp_path / "browser-audit.jsonl"
    ).read_text(encoding="utf-8").splitlines() if line]
    assert evidence["sessionId"] == session_id
    assert evidence["status"] == "idle"
    assert evidence["publicApi"] == ["runProfile", "agents.create", "followup", "whenIdle"]
    lifecycle = [json.loads(line) for line in (
        tmp_path / "browser-lifecycle.jsonl"
    ).read_text(encoding="utf-8").splitlines() if line]
    assert "REAL_BROWSER_AGENTLOOP_COMPLETE\n" in result.stdout
    assert [row["phase"] for row in lifecycle if row["phase"] in {"Root shutdown:start", "Root shutdown:end"}] == [
        "Root shutdown:start", "Root shutdown:end"
    ]
    assert [row for row in lifecycle if row["phase"] == "node-before-exit"] == [
        {"phase": "node-before-exit", "detail": 0, "time": lifecycle[-1]["time"]}
    ]
    assert not [row for row in lifecycle if row["phase"] in {
        "uncaught-exception", "unhandled-rejection", "cleanup-failed"
    }]
    assert any(row["kind"] == "plugin-disposed" for row in audit)
    assert any(row["kind"] == "agent-disposed" and row["completed"] is True for row in audit)
    filters = [row for row in audit if row["kind"] == "tool-filter"]
    assert len(filters) == 5
    assert all(row["first"] == row["second"] == row["executable"] for row in filters)
    assert sorted(row["name"] for row in filters if row["first"]) == sorted(
        f"mcp__{server['name']}__{name}" for name in server["enabled_tools"]
    )
    assert [row["first"] for row in filters if row["name"] == "mcp__playwright__browser_close"] == [False]
    assert [row for row in audit if row["kind"] == "tool-resolution-disposed"] == [
        {"kind": "tool-resolution-disposed", "remaining": []}
    ]
    requests = [row for row in audit if row["kind"] == "model-request"]
    assert len(requests) == 7
    assert all(row["provider"] == "kimi-gw" and row["model"] == "offline-unused" for row in requests)
    assert requests[0]["toolCatalog"] == [
        "mcp__playwright__browser_click", "mcp__playwright__browser_navigate",
        "mcp__playwright__browser_snapshot", "mcp__playwright__browser_type",
    ]
    calls = [block for event in evidence["events"] if event["type"] == "assistant/message"
             for block in event["data"]["message"]["content"] if block["type"] == "tool-call"]
    outcomes = [event["data"]["message"] for event in evidence["events"] if event["type"] == "tool/result"]
    assert len(calls) == len(outcomes) == 6
    assert [call["id"] for call in calls] == [f"browser-call-{index}" for index in range(1, 7)]
    assert [call["name"] for call in calls] == [
        "mcp__playwright__browser_navigate", "mcp__playwright__browser_type",
        "mcp__playwright__browser_snapshot", "mcp__playwright__browser_click",
        "mcp__playwright__browser_close", "mcp__playwright__browser_navigate",
    ]
    assert [outcome["toolCallId"] for outcome in outcomes] == [call["id"] for call in calls]
    texts = ["\n".join(block.get("text", "") for block in outcome["content"]
                       if block["type"] == "text") for outcome in outcomes]
    assert texts[0]
    assert all(outcome.get("isError", False) is False for outcome in outcomes[:4])
    assert "harness browser proof" in texts[1]
    assert re.search(r"textbox.*harness browser proof", texts[2], re.S | re.I)
    confirmed = [row for row in audit if row["kind"] == "tool-result" and row["callId"] == "browser-call-4"]
    assert len(confirmed) == 1 and confirmed[0]["isError"] is False
    assert re.search(r"confirmed:\s*harness browser proof", confirmed[0]["text"], re.I)
    assert outcomes[4]["isError"] is True and "UNKNOWN_TOOL" in texts[4]
    assert outcomes[5]["isError"] is True
    assert "系统拦截：" in texts[5] and "以完全相同参数调用 2 次" in texts[5]
    admissions = [row for row in audit if row["kind"] == "admission"
                  and row["name"].startswith("mcp__playwright__")]
    dispatches = [row for row in audit if row["kind"] == "dispatch-start"
                  and row["name"].startswith("mcp__playwright__")]
    assert len(admissions) == 6 and len(dispatches) == 4
    assert [row["callId"] for row in admissions] == [f"browser-call-{index}" for index in range(1, 7)]
    assert [row["callId"] for row in dispatches] == [f"browser-call-{index}" for index in range(1, 5)]
    assert all(row["isError"] is False for row in audit if row["kind"] == "dispatch-result")
    denied = [row for row in audit if row["kind"] == "tool-result" and row["callId"] == "browser-call-5"]
    assert len(denied) == 1 and denied[0]["isError"] is True and "UNKNOWN_TOOL" in denied[0]["text"]
    assert not [row["callId"] for row in dispatches if row["callId"] == "browser-call-5"]
    guard_denied = [row for row in audit if row["kind"] == "tool-result" and row["callId"] == "browser-call-6"]
    assert len(guard_denied) == 1 and guard_denied[0]["isError"] is True
    assert "完全相同参数" in guard_denied[0]["text"]
    turn_ends = [event for event in evidence["events"] if event["type"] == "turn/end"]
    assert turn_ends[-1]["data"]["reason"]["kind"] == "completed"
    assistant_texts = [block.get("text", "") for event in evidence["events"]
                       if event["type"] == "assistant/message"
                       for block in event["data"]["message"]["content"] if block["type"] == "text"]
    assert assistant_texts == ["BROWSER_AGENTLOOP_OK"]


def test_real_combined_testcase_and_web_create_only(tmp_path, monkeypatch):
    async def verify():
        from deeptutor.testlab_backend.provider.host_integration import install_testcase_preload

        original = "globalThis.originalTestcaseAndWebPreload = true;\n"
        preload = tmp_path / "combined.cjs"
        # The plugin row itself contains the marker selected by the Host installer.
        preload.write_text(original + "// testlab-tool-guard\n", encoding="utf-8")
        altered = tmp_path / "altered-testcase"
        altered.mkdir()
        manifest = json.loads((TESTCASE / "package.json").read_text(encoding="utf-8"))
        manifest["peerDependencies"]["@deepseek-ai/dsh-scope"] = "0.0.0"
        (altered / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
        (altered / "index.js").write_text("export {}", encoding="utf-8")
        with __import__("pytest").raises(RuntimeError, match="absent|incompatible"):
            install_testcase_preload(preload, altered, node_bin=NODE)
        assert preload.read_text(encoding="utf-8") == original + "// testlab-tool-guard\n"

        assets = replace(
            dsh_driver_generic._build_assets_for("testcase_generator_agent"),
            prompt_base_file=None, prompt_loader=lambda: "offline TestCase composition probe",
        )
        session_id = f"session-{uuid4()}"
        host = TestcaseHostRun(RuntimeBinding(
            domain="testcase", runId=uuid4().hex, sessionId=session_id,
            projectId=str(uuid4()), userId=str(uuid4()),
        ), endpoint="http://127.0.0.1:1", package_path=TESTCASE)
        assets = host.assets(assets)
        prepared = PreparedRuntime([], {}, execution_id="combined", execution_root=tmp_path)
        rendered = await render_patch_yml_for_assets(
            assets, "combined", model_override=UNUSED_MODEL, prepared=prepared,
        )
        rows = _create_only_rows(_load_dsh_rows(rendered), plugin=host.patch_row(), cwd=tmp_path)
        assert any(item.get("id") == "testlab-tool-guard" for row in rows for item in (row.get("insert") or []))
        # Keep the actual TestCase+Web activation; remove only unrelated CLI model/tools.
        install_testcase_preload(preload, TESTCASE, node_bin=NODE, enable_web_guard=True)
        installed = preload.read_text(encoding="utf-8")
        assert installed.count(original) == 1
        assert installed.count("const testcasePeerURLs =") == 1
        assert installed.count("const webPeerURLs =") == 1
        assert installed.count("globalThis.__testlabTestcaseAuthorize") == 1
        testcase_entries = re.search(r"const testcasePeerURLs = new Map\((.*?)\);", installed, re.S)
        web_entries = re.search(r"const webPeerURLs = new Map\((.*?)\);", installed, re.S)
        assert testcase_entries and web_entries
        testcase_scope = dict(json.loads(testcase_entries[1]))["@deepseek-ai/dsh-scope"]
        assert dict(json.loads(web_entries[1]))["@deepseek-ai/dsh-scope"] == testcase_scope
        rendered.write_text(__import__("yaml").dump(rows, Dumper=_AuthorizationDumper), encoding="utf-8")
        result = run_create_session(rendered, preload, tmp_path / "home", tmp_path, session_id, {
            "TESTLAB_DSH_TESTCASE_PROVIDER_TOKEN": "isolated-unused-provider-token",
            "TESTLAB_DSH_TESTCASE_BRIDGE_TOKEN": "isolated-unused-bridge-token",
        })
        assert result.returncode == 0, result.stdout[-8000:] + result.stderr[-8000:]
        evidence = json.loads(result.stdout)
        assert evidence["sessionId"] == session_id
        assert evidence["domainEvidence"]["skillProvider"] == "testlab-domain-testcase"
        assert evidence["domainEvidence"]["hasPersona"] is True
        assert evidence["domainEvidence"]["projection"]["counts"] == {"reads": 0, "saves": 0}
        assert "Web guard Agent scope carrier is unavailable" not in result.stderr
        assert "testcase Agent scope carrier is unavailable" not in result.stderr

    awaitable = verify()
    if awaitable is None:
        raise AssertionError("combined DSH verification did not execute")
    asyncio.run(awaitable)

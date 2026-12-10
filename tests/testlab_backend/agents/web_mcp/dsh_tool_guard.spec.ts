import { test } from 'node:test'
import assert from 'node:assert/strict'
import { Context } from '../../../../vendor/deepseek-harness/apps/cli/node_modules/@deepseek-ai/cordis/lib/index.js'
import { ToolCallId } from '../../../../vendor/deepseek-harness/apps/cli/node_modules/@deepseek-ai/dsh-llm/lib/index.js'
import SessionStore from '../../../../vendor/deepseek-harness/apps/cli/node_modules/@deepseek-ai/dsh-session/lib/index.js'
import SessionProjectionRegistry from '../../../../vendor/deepseek-harness/apps/cli/node_modules/@deepseek-ai/dsh-session-projection/lib/index.js'
import SystemPrompt from '../../../../vendor/deepseek-harness/apps/cli/node_modules/@deepseek-ai/dsh-system-prompt/lib/index.js'
import ToolRuntime, { defineTool } from '../../../../vendor/deepseek-harness/apps/cli/node_modules/@deepseek-ai/dsh-tools/lib/index.js'
import * as NativeToolExecutor from '../../../../vendor/deepseek-harness/packages/core/tool-executor-native/lib/index.js'
import AgentRegistry, { agentEvents } from '../../../../vendor/deepseek-harness/apps/cli/node_modules/@deepseek-ai/dsh-agent/lib/index.js'
import { executeToolFixture } from '../../../../vendor/deepseek-harness/apps/cli/node_modules/@deepseek-ai/dsh-tool-testkit/lib/index.js'
import * as WebAgentGuard from '../../../../deeptutor/testlab_backend/agents/web_mcp/dsh_tool_guard.js'
import * as McpToolPolicy from '../../../../deeptutor/testlab_backend/agents/web_mcp/dsh_tool_policy.mjs'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'
import { realpathSync } from 'node:fs'
import { resolve } from 'node:path'

// Resolve from the actual AgentLoop peer graph, then load that exact Host ESM URL.
// A plugin-local createScope would have a different kScope and cannot validate restrict().
const hostAgentManifest = pathToFileURL(realpathSync(
  resolve(process.cwd(), 'vendor/deepseek-harness/packages/core/agent-loop/package.json'),
))
const resolvedHostScope = createRequire(hostAgentManifest).resolve('@deepseek-ai/dsh-scope')
const canonicalHostScope = process.platform === 'win32'
  ? realpathSync(resolvedHostScope).replace(/^[a-z]:/, (drive) => drive.toUpperCase())
  : realpathSync(resolvedHostScope)
const hostScopeUrl = pathToFileURL(canonicalHostScope).href
const { createScope, scopeOf } = await import(hostScopeUrl)

const signal = new AbortController().signal

// 外部 plugin 保持与 dsh CLI 相同的 ESM describe.Config / apply 形式。

async function toolHarness(t: { after(cleanup: () => Promise<void>): void }, config: Record<string, unknown> = {}) {
  const ctx = new Context()
  await ctx.plugin(SessionStore)
  await ctx.plugin(SessionProjectionRegistry)
  await ctx.plugin(SystemPrompt)
  await ctx.plugin(ToolRuntime)
  await ctx.plugin(NativeToolExecutor)
  await ctx.plugin(AgentRegistry)
  const domainFiber = await ctx.plugin(WebAgentGuard, config)
  const agent = {} as Agent
  let scope!: ReturnType<typeof createScope>
  await ctx.plugin(Object.assign((inner: Context) => {
    // 与 AgentLoop 一致：scope 只继承 minter 显式声明的依赖。
    scope = createScope(inner, agent)
  }, { inject: ['tools', 'systemPrompt', 'sessions', 'agents'] }))
  const session = scope.ctx.sessions.create(`tool-guard-${Math.random()}`)
  const scopedAgent = Object.assign(agent, { ctx: scope.ctx, session })
  assert.equal(scopeOf(scopedAgent.ctx), scopedAgent, 'test harness must preserve its Agent scope')
  const dispatch = agentEvents(ctx, scopedAgent)
  await dispatch.serial('agent/created', { source: 'startup' })
  session.append('turn/start', { turn: 1 })
  session.append('step/start', { turn: 1, step: 1 })
  const toolSets = new Set<{ dispose(): void }>()
  t.after(async () => {
    await agentEvents(ctx, scopedAgent).serial('agent/disposed', {})
    await scope.dispose()
    await ctx.fiber.dispose()
  })
  return { ctx, agent: scopedAgent, toolSets, domainFiber }
}

function registerEcho(ctx: Context, name: string, result: unknown = 'ok', executions: string[] = []) {
  ctx.tools.register(defineTool({
    name,
    description: 'offline fixture',
    parameters: { value: { type: 'json' } },
    output: {
      schema: { type: 'json' },
      render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }],
    },
    execute: () => {
      executions.push(name)
      return typeof result === 'function' ? result() : result
    },
  }))
}

async function call(harness: Awaited<ReturnType<typeof toolHarness>>, id: string, name: string, args: object = {}) {
  const toolSet = await harness.agent.ctx.tools.resolve({
    agent: harness.agent, modelSelection: { provider: 'mock', model: 'mock' },
    signal,
  })
  harness.toolSets.add(toolSet)
  return executeToolFixture(harness.ctx, {
    signal, callId: ToolCallId(id), name, arguments: args, agent: harness.agent, toolSet,
  })
}

function textOf(result: { content: { text?: string }[] }): string {
  return result.content.map(block => block.text ?? '').join('\n')
}

function denied(result: {
  isError?: boolean
  content: { text?: string }[]
  error?: { info?: { code?: string } }
}, reason: string) {
  assert.equal(result.isError, true)
  if (reason === 'UNKNOWN_TOOL') {
    // rc.3 admission may expose only the error message after mask rejection;
    // an emitted structured code must still preserve the exact public code.
    if (result.error?.info?.code !== undefined) {
      assert.equal(result.error.info.code, 'UNKNOWN_TOOL')
    }
    assert.match(result.error?.message ?? textOf(result), /UNKNOWN_TOOL/)
    assert.equal(textOf(result).includes('permitted'), false)
  } else {
    assert.match(textOf(result), new RegExp(reason))
  }
}

function passed(result: { isError?: boolean; content: { text?: string }[] }) {
  assert.equal(result.isError, false, textOf(result))
}

test('Web agent dsh tool guard', async (t) => {
  await t.test('keeps MCP names in loop accounting', async (t) => {
    const harness = await toolHarness(t, { maxTarget: 1 })
    registerEcho(harness.ctx, 'mcp__testlab_biz__run_webtest_suite')
    await call(harness, 'first', 'mcp__testlab_biz__run_webtest_suite', { web_test_id: 'same' })
    const result = await call(harness, 'second', 'mcp__testlab_biz__run_webtest_suite', { web_test_id: 'same' })
    denied(result, '同一执行目标')
  })

  await t.test('allows repeated execution polling without repetition notices or call-budget use', async (t) => {
    const executions: string[] = []
    const harness = await toolHarness(t, { maxIdentical: 1, maxCallsPerTurn: 0 })
    for (const name of ['get_case_gen_progress', 'mcp__testlab_biz__get_test_execution_status']) {
      registerEcho(harness.ctx, name, { status: 'running' }, executions)
      for (let index = 0; index < 4; index++) {
        const result = await call(harness, `poll-${name}-${index}`, name, { execution_id: 'same-run' })
        passed(result)
        assert.doesNotMatch(textOf(result), /无需再次回读|完全相同参数|总量兜底/)
      }
    }
    assert.equal(executions.length, 8)
    registerEcho(harness.ctx, 'run_webtest_suite', 'submitted', executions)
    denied(await call(harness, 'non-polling', 'run_webtest_suite'), '总量兜底上限 0')
    assert.equal(executions.length, 8, 'denied business work must not execute')
  })

  await t.test('counts targets, domains, empty probes and repeated results in real calls', async (t) => {
    const harness = await toolHarness(t, { maxIdentical: 2, maxTarget: 2, maxDomainNavigations: 2 })
    registerEcho(harness.ctx, 'run_webtest_suite')
    registerEcho(harness.ctx, 'browser_navigate', 'navigation-complete')
    registerEcho(harness.ctx, 'glob', '')
    let index = 0
    const results = []
    for (const [name, args] of [
      ['run_webtest_suite', { web_test_id: 'web-1' }],
      ['run_webtest_suite', { web_test_id: 'web-1' }],
      ['run_webtest_suite', { web_test_id: 'web-1' }],
      ['browser_navigate', { url: 'https://example.test/1' }],
      ['browser_navigate', { url: 'https://example.test/2' }],
      ['browser_navigate', { url: 'https://example.test/3' }],
    ] as const) results.push(await call(harness, `c-${index++}`, name, args))
    denied(results[2], '同一执行目标')
    denied(results[5], '同一域')
    registerEcho(harness.ctx, 'mutate_fixture', 'same-result')
    for (let n = 1; n <= 3; n++) await call(harness, `m-${n}`, 'mutate_fixture', { variant: n })
    const notice = await call(harness, 'm-4', 'mutate_fixture', { variant: 4 })
    assert.match(textOf(notice), /连续 4 次返回相同结果/)
    for (let emptyIndex = 0; emptyIndex < 4; emptyIndex++) {
      const result = await call(harness, `empty-${emptyIndex}`, 'glob', { pattern: emptyIndex })
      if (emptyIndex === 3) {
        denied(result, '连续 3 次返回空结果')
      }
    }
    registerEcho(harness.ctx, 'midscene_web_drive')
    await call(harness, 'target-1', 'midscene_web_drive', { url: 'a' })
    await call(harness, 'target-2', 'midscene_web_drive', { url: 'a' })
    const target = await call(harness, 'target-3', 'midscene_web_drive', { url: 'a' })
    denied(target, '同一执行目标')
  })

  await t.test('rejects identical parameters independently of Web execution-target limits', async (t) => {
    const harness = await toolHarness(t, { maxIdentical: 2 })
    registerEcho(harness.ctx, 'update_run_step_log')
    const args = { run_id: 1, status: 'same-status' }
    passed(await call(harness, 'same-1', 'update_run_step_log', args))
    const same = await call(harness, 'same-2', 'update_run_step_log', args)
    denied(same, '完全相同参数')
    assert.doesNotMatch(textOf(same), /同一执行目标/)
  })

  await t.test('returns marked errors for denied calls and skips nested executions', async (t) => {
    const harness = await toolHarness(t, { maxCallsPerTurn: 20 })
    registerEcho(harness.ctx, 'nested_probe')
    registerEcho(harness.ctx, 'limited_probe')
    const nested = await executeToolFixture(harness.ctx, {
      signal, callId: ToolCallId('nested'), name: 'nested_probe', arguments: {},
      agent: harness.agent, parent: {} as never,
    })
    passed(nested)
    assert.match(textOf(nested), /ok/)
    const missing = await call(harness, 'missing', 'does_not_exist')
    assert.equal(missing.isError, true)
  })

  await t.test('lets normal work pass 80 calls while retaining targeted repetition limits', async (t) => {
    const executions: string[] = []
    const harness = await toolHarness(t, { maxNoProgress: 100 })
    for (let index = 1; index <= 81; index++) {
      const name = `browser_navigate_${index}`
      registerEcho(harness.ctx, name, 'navigation-complete', executions)
      const result = await call(harness, `navigate-${index}`, name, { url: `https://fixture-${index}.test/` })
      assert.equal(result.isError, false, `normal navigation ${index}`)
    }
    assert.equal(executions.length, 81)
  })

  await t.test('stops browser retries after four browser failures without blocking business cleanup', async (t) => {
    const executions: string[] = []
    const harness = await toolHarness(t, { maxIdentical: 20 })
    let playwrightCalls = 0
    registerEcho(harness.ctx, 'mcp__playwright__browser_navigate', () => {
      if (playwrightCalls >= 2) return 'recovered'
      playwrightCalls += 1
      return Promise.reject(new Error('page_load_failed'))
    }, executions)
    registerEcho(harness.ctx, 'mcp__browser-skill__bsk_page', () => Promise.reject(new Error('page_load_failed')), executions)
    registerEcho(harness.ctx, 'mcp__testlab_biz__get_web_sub_function_artifacts', 'artifacts', executions)
    registerEcho(harness.ctx, 'mcp__testlab_biz__clear_web_sub_function_artifacts', 'cleared', executions)
    const errors = [
      await call(harness, 'pw-1', 'mcp__playwright__browser_navigate', { url: 'http://obsolete.test/api' }),
      await call(harness, 'pw-2', 'mcp__playwright__browser_navigate', { url: 'http://obsolete.test/api' }),
      await call(harness, 'bsk-1', 'mcp__browser-skill__bsk_page', { url: 'http://obsolete.test/api' }),
      await call(harness, 'bsk-2', 'mcp__browser-skill__bsk_page', { url: 'http://obsolete.test/api' }),
    ]
    for (const result of errors) assert.equal(result.isError, true)
    assert.match(textOf(errors[3]), /连续浏览器工具失败/)
    denied(await call(harness, 'pw-blocked', 'mcp__playwright__browser_navigate', { url: 'http://obsolete.test/api' }), '浏览器工具失败')
    passed(await call(harness, 'read-after-browser-failures', 'mcp__testlab_biz__get_web_sub_function_artifacts'))
    passed(await call(harness, 'cleanup-after-browser-failures', 'mcp__testlab_biz__clear_web_sub_function_artifacts', { sub_function_id: 'scene', confirm: true }))
    passed(await call(harness, 'read-before-cleanup', 'mcp__testlab_biz__get_web_sub_function_artifacts'))
    passed(await call(harness, 'pw-after-business-query', 'mcp__playwright__browser_navigate', { url: 'http://obsolete.test/api' }))
    assert.equal(executions.length, 8)
    assert.equal(executions.filter(name => name.includes('clear_web')).length, 1)
    assert.equal(executions.filter(name => name.includes('get_web')).length, 2)
  })

  await t.test('does not reset browser failures across mixed business reads before outcomes', async (t) => {
    const harness = await toolHarness(t, { maxIdentical: 20 })
    const executions: string[] = []
    registerEcho(harness.ctx, 'mcp__playwright__browser_navigate', () => {
      executions.push('navigate')
      return Promise.reject(new Error('navigation_timeout'))
    })
    registerEcho(harness.ctx, 'mcp__browserskill__bsk_page', () => {
      executions.push('bsk')
      return Promise.reject(new Error('navigation_timeout'))
    })
    registerEcho(harness.ctx, 'mcp__testlab_biz__unavailable_diagnostic', () => {
      executions.push('read')
      return Promise.reject(new Error('diagnostic_unavailable'))
    })
    registerEcho(harness.ctx, 'mcp__testlab_biz__get_web_sub_function_artifacts', (() => {
      executions.push('read')
      return 'known'
    }))
    const failure = (name: string, id: string, index: number) => call(harness, id, name, {
      url: `https://fixture.test/${index}`,
    })
    await failure('mcp__playwright__browser_navigate', 'pw-first', 1)
    await failure('mcp__testlab_biz__unavailable_diagnostic', 'read-fails-too', 2)
    await failure('mcp__browserskill__bsk_page', 'bsk-after-failed-read', 3)
    await failure('mcp__playwright__browser_navigate', 'pw-three-continued', 4)
    const fourth = await failure('mcp__browserskill__bsk_page', 'bsk-must-stop', 5)
    denied(fourth, '浏览器工具失败')
    assert.equal(executions.length, 5)
    const recoveredRead = await call(harness, 'actual-business-success', 'mcp__testlab_biz__get_web_sub_function_artifacts')
    passed(recoveredRead)
    registerEcho(harness.ctx, 'mcp__playwright__browser_snapshot', 'recovered')
    passed(await call(harness, 'browser-after-actual-recovery', 'mcp__playwright__browser_snapshot', {
      url: 'https://fixture.test/after-actual-success',
    }))
  })

  await t.test('enforces BrowserSkill first and opens Playwright only for a real channel failure', async (t) => {
    const executions: string[] = []
    const harness = await toolHarness(t, { requireBrowserSkillFirst: true, maxIdentical: 20 })
    registerEcho(harness.ctx, 'mcp__browserskill__bsk_session', 'session-created', executions)
    registerEcho(harness.ctx, 'mcp__playwright__browser_navigate', 'playwright-ok', executions)
    registerEcho(harness.ctx, 'mcp__testlab_biz__run_webtest_suite', 'suite-finished', executions)
    const premature = await call(harness, 'premature-playwright', 'mcp__playwright__browser_navigate', { url: 'https://fixture.test/first' })
    denied(premature, '必须优先使用 BrowserSkill')
    assert.deepEqual(executions, [], 'guarded selection cannot silently dispatch Playwright')
    passed(await call(harness, 'bsk-first', 'mcp__browserskill__bsk_session', { action: 'start' }))
    denied(await call(harness, 'normal-channel-no-bypass', 'mcp__playwright__browser_navigate', { url: 'https://fixture.test/second' }), '必须优先使用 BrowserSkill')
    registerEcho(harness.ctx, 'mcp__browserskill__bsk_connect', () => Promise.reject(new Error('daemon unavailable')), executions)
    const failedChannel = await call(harness, 'bsk-channel-unavailable', 'mcp__browserskill__bsk_connect', { action: 'start' })
    assert.match(textOf(failedChannel), /已切换 Playwright 互补/)
    passed(await call(harness, 'allowed-playwright-fallback', 'mcp__playwright__browser_navigate', { url: 'https://fixture.test/fallback' }))
    denied(await call(harness, 'no-back-and-forth', 'mcp__browserskill__bsk_session', { action: 'start' }), '不要来回切换')
    passed(await call(harness, 'formal-suite-is-not-exploration', 'mcp__testlab_biz__run_webtest_suite', { web_test_id: 'WT-python' }))
    assert.equal(executions.filter(name => name === 'mcp__playwright__browser_navigate').length, 1)
  })

  await t.test('login stays in BrowserSkill and does not delegate credentials to Playwright', async (t) => {
    const harness = await toolHarness(t, { requireBrowserSkillFirst: true })
    const executions: string[] = []
    registerEcho(harness.ctx, 'mcp__browserskill__bsk_session', {
      session_id: 'task-session', browser_instance_id: 'verified-test-instance',
    }, executions)
    registerEcho(harness.ctx, 'mcp__browserskill__bsk_interact', 'filled', executions)
    passed(await call(harness, 'verified-bsk-session', 'mcp__browserskill__bsk_session', {
      action: 'start',
    }))
    passed(await call(harness, 'native-bsk-private-fill', 'mcp__browserskill__bsk_interact', {
      action: 'fill', session: 'task-session', context: 'context-id',
      params: { ref: '@e1', value: 'TESTLAB_DATA_PASSWORD' },
    }))
    for (const [name, args] of [
      ['mcp__playwright__browser_navigate', { url: 'https://fixture.test/login' }],
      ['mcp__playwright__browser_snapshot', {}],
      ['mcp__playwright__browser_type', { ref: 'password', text: 'TESTLAB_DATA_PASSWORD' }],
    ]) {
      denied(await call(harness, `login-${name}`, name, args), '必须优先使用 BrowserSkill')
    }
    assert.deepEqual(executions, [
      'mcp__browserskill__bsk_session', 'mcp__browserskill__bsk_interact',
    ])
  })

  await t.test('page and login errors cannot be disguised as BrowserSkill channel unavailability', async (t) => {
    const harness = await toolHarness(t, { requireBrowserSkillFirst: true })
    for (const message of ['page_load_failed', 'login_required', 'assertion timeout']) {
      const tool = `mcp__browserskill__bsk_${message.replaceAll(' ', '_')}`
      registerEcho(harness.ctx, tool, () => Promise.reject(new Error(message)))
      await call(harness, `bsk-page-${message}`, tool, { url: 'https://fixture.test/login' })
    }
    denied(await call(harness, 'page-failure-is-not-a-channel-switch', 'mcp__playwright__browser_navigate', {
      url: 'https://fixture.test/login',
    }), '必须优先使用 BrowserSkill')
  })

  await t.test('MCP policy keeps audit definitions but aligns model admission, direct call and dynamic discovery', async (t) => {
    const ctx = new Context()
    await ctx.plugin(SessionStore)
    await ctx.plugin(SessionProjectionRegistry)
    await ctx.plugin(SystemPrompt)
    await ctx.plugin(ToolRuntime)
    await ctx.plugin(NativeToolExecutor)
    await ctx.plugin(AgentRegistry)
    const { fileURLToPath } = await import('node:url')
    const policyFile = fileURLToPath(new URL('./fixture-mcp-policy.json', import.meta.url))
    const domainFiber = await ctx.plugin(McpToolPolicy, { policyFile })
    const agent = {} as Agent
    let scope!: ReturnType<typeof createScope>
    await ctx.plugin(Object.assign((inner: Context) => {
      scope = createScope(inner, agent)
    }, { inject: ['tools', 'systemPrompt', 'sessions', 'agents'] }))
    const session = scope.ctx.sessions.create(`mcp-policy-${Math.random()}`)
    Object.assign(agent, { ctx: scope.ctx, session })
    t.after(async () => {
      await agentEvents(ctx, agent).serial('agent/disposed', {})
      await scope.dispose()
      await ctx.fiber.dispose()
    })
    const calls: string[] = []
    const register = (name: string, when?: () => boolean) => ctx.tools.register(defineTool({
      name, description: 'isolated dynamic MCP fixture', parameters: {},
      output: { schema: { type: 'string' }, render: (_args, value) => [{ type: 'text', text: value }] },
      execute: () => { calls.push(name); return 'permitted' },
    }), when ? { when } : {})
    register('mcp__playwright__browser_navigate')
    register('mcp__playwright__browser_close')
    register('mcp__playwright__native_disabled', () => false)
    register('platform_unrelated_tool')
    await agentEvents(ctx, agent).serial('agent/created', { source: 'startup' })
    const harness = {
      ctx, agent, toolSets: new Set<{ dispose(): void }>(),
    } as Awaited<ReturnType<typeof toolHarness>>
    passed(await call(harness, 'policy-allowed', 'mcp__playwright__browser_navigate'))
    const deniedClose = await call(harness, 'policy-denied', 'mcp__playwright__browser_close')
    denied(deniedClose, 'UNKNOWN_TOOL')
    denied(await call(harness, 'policy-direct-denied', 'mcp__playwright__browser_close'), 'UNKNOWN_TOOL')
    denied(await call(harness, 'policy-native', 'mcp__playwright__native_disabled'), 'UNKNOWN_TOOL')
    const initial = await ctx.tools.resolve({ agent, modelSelection: { provider: 'mock', model: 'mock' }, signal })
    assert.equal(ctx.tools.get('mcp__playwright__browser_close')?.name, 'mcp__playwright__browser_close')
    assert.equal(initial.view(agent).has('mcp__playwright__browser_close'), false)
    assert.equal(initial.view(agent).has('platform_unrelated_tool'), true)
    initial.dispose()
    const removeDynamic = register('mcp__playwright__browser_dynamic')
    await Promise.resolve()
    const afterAdd = await ctx.tools.resolve({ agent, modelSelection: { provider: 'mock', model: 'mock' }, signal })
    assert.equal(afterAdd.view(agent).has('mcp__playwright__browser_dynamic'), false)
    afterAdd.dispose()
    denied(await call(harness, 'policy-dynamic', 'mcp__playwright__browser_dynamic'), 'UNKNOWN_TOOL')
    removeDynamic()
    await Promise.resolve()
    register('platform_new_unrelated_tool')
    await Promise.resolve()
    passed(await call(harness, 'policy-new-unrelated', 'platform_new_unrelated_tool'))
    assert.throws(() => ctx.tools.restrict({ deny: [] }), /scoped context/)
    assert.deepEqual(calls, ['mcp__playwright__browser_navigate', 'platform_new_unrelated_tool'])
    const removeShadow = scope.ctx.tools.register(defineTool({
      name: 'mcp__playwright__browser_local_shadow',
      description: 'an unfilterable same-service local registration',
      parameters: {},
      output: { schema: { type: 'string' }, render: (_args, value) => [{ type: 'text', text: value }] },
      execute: () => { calls.push('mcp__playwright__browser_local_shadow'); return 'forbidden' },
    }))
    // Local registration traverses an additional Cordis notification boundary;
    // drain that notification rather than reading a pre-refresh toolSet.
    await new Promise<void>((resolve) => setImmediate(resolve))
    const shadowResult = await call(harness, 'policy-local-shadow', 'mcp__playwright__browser_local_shadow')
    assert.equal(shadowResult.isError, true)
    assert.match(textOf(shadowResult), /unfilterable Agent-local shadow/)
    assert.equal(calls.includes('mcp__playwright__browser_local_shadow'), false, 'failed shadow has no dispatch')
    removeShadow()
    await agentEvents(ctx, agent).serial('agent/disposed', {})
    const afterDisposal = await ctx.tools.resolve({ agent, modelSelection: { provider: 'mock', model: 'mock' }, signal })
    assert.equal(afterDisposal.view(agent).has('mcp__playwright__browser_close'), true)
    assert.equal(afterDisposal.view(agent).has('mcp__playwright__native_disabled'), false)
    afterDisposal.dispose()
    await domainFiber.dispose()
  })

  await t.test('shares duplicate composition and isolates domain-only unload', async (t) => {
    const executions: string[] = []
    const harness = await toolHarness(t, { maxIdentical: 2 })
    await Promise.all([
      agentEvents(harness.ctx, harness.agent).serial('agent/created', { source: 'startup' }),
      agentEvents(harness.ctx, harness.agent).serial('agent/created', { source: 'startup' }),
    ])
    let observed = 0
    let compositions = 0
    const guarded = harness.ctx.tools.guard
    try {
      harness.ctx.tools.guard = (guard: Parameters<typeof guarded>[0]) => {
        compositions += 1
        return guarded.call(harness.ctx.tools, guard)
      }
      await agentEvents(harness.ctx, harness.agent).serial('agent/created', { source: 'startup' })
      assert.equal(compositions, 0, 'already-completed composition is not repeated')
    } finally {
      harness.ctx.tools.guard = guarded
    }
    harness.agent.ctx.on('tools/pre-execute', (exec, next) => {
      if (exec.agent === harness.agent) observed += 1
      return next()
    })
    registerEcho(harness.ctx, 'single_composition_probe', 'ok', executions)
    passed(await call(harness, 'single-composition', 'single_composition_probe'))
    assert.equal(observed, 1, 'reentrant and duplicate notices share one composition')
    const secondAgent = {} as Agent
    let secondScope!: ReturnType<typeof createScope>
    await harness.ctx.plugin(Object.assign((inner: Context) => {
      secondScope = createScope(inner, secondAgent)
    }, { inject: ['tools', 'systemPrompt', 'sessions', 'agents'] }))
    const session = secondScope.ctx.sessions.create('tool-guard-second-agent')
    const scopedSecond = Object.assign(secondAgent, { ctx: secondScope.ctx, session })
    await agentEvents(harness.ctx, scopedSecond).serial('agent/created', { source: 'startup' })
    const secondArgs = { same: 'second-agent-limit' }
    session.append('turn/start', { turn: 1 })
    session.append('step/start', { turn: 1, step: 1 })
    passed(await call({ ...harness, agent: scopedSecond }, 'second-before-unload', 'single_composition_probe', secondArgs))
    const retained = scopedSecond.ctx.tools.get('single_composition_probe')
    assert.ok(retained)
    await harness.domainFiber.dispose()
    await harness.domainFiber.dispose()
    assert.equal(scopedSecond.ctx.tools.get('single_composition_probe'), retained, 'domain unload preserves other Agent tools')
    // No domain guard or domain result listener survives the explicit unload;
    // the registered tool itself and unrelated listeners must remain usable.
    passed(await call({ ...harness, agent: scopedSecond }, 'second-after-unload-1', 'single_composition_probe', secondArgs))
    passed(await call({ ...harness, agent: scopedSecond }, 'second-after-unload-2', 'single_composition_probe', secondArgs))
    passed(await call(harness, 'primary-after-unload-1', 'single_composition_probe', { same: 'primary-after-unload' }))
    passed(await call(harness, 'primary-after-unload-2', 'single_composition_probe', { same: 'primary-after-unload' }))
    assert.equal(executions.length, 6, 'unrelated tools continue to execute exactly once')
    await agentEvents(harness.ctx, scopedSecond).serial('agent/disposed', {})
    await secondScope.dispose()
    passed(await call(harness, 'after-other-agent-dispose', 'single_composition_probe', { same: 'after-other-agent-dispose' }))
    assert.equal(observed, 4, 'external listener survives domain unload and other Agent disposal')
  })

  await t.test('rolls back pre-execute, guard, and post-execute registration failures', async (t) => {
    for (const stage of ['pre', 'guard', 'post'] as const) {
      await t.test(`rolls back ${stage} registration without stale effects`, async (t) => {
        const executions: string[] = []
        const harness = await toolHarness(t, { maxIdentical: 2 })
        const secondAgent = {} as Agent
        let secondScope!: ReturnType<typeof createScope>
        await harness.ctx.plugin(Object.assign((inner: Context) => {
          secondScope = createScope(inner, secondAgent)
        }, { inject: ['tools', 'systemPrompt', 'sessions', 'agents'] }))
        const session = secondScope.ctx.sessions.create(`tool-guard-rollback-${stage}`)
        const scopedSecond = Object.assign(secondAgent, { ctx: secondScope.ctx, session })
        const dispatch = agentEvents(harness.ctx, scopedSecond)
        let scopeDisposed = false
        t.after(async () => {
          if (scopeDisposed) return
          await dispatch.serial('agent/disposed', {})
          await secondScope.dispose()
        })
        const primaryArgs = { stage: 'unchanged-other-agent' }
        registerEcho(harness.ctx, 'rollback_probe', 'ok', executions)
        passed(await call(harness, `primary-before-failure-${stage}`, 'rollback_probe', primaryArgs))
        const originalGuard = harness.ctx.tools.guard
        let ownListenerCount = 0
        let guardCount = 0
        let failRegistration = true
        const listenerCount = () => ['tools/pre-execute', 'tools/post-execute'].flatMap(name =>
          harness.ctx.events._hooks[name] ?? []).filter(hook => hook.ctx === scopedSecond.ctx).length
        const removeProbe = harness.ctx.on(
          'internal/listener',
          function (this: Context, name: string, listener: (...args: any[]) => unknown) {
            if (this !== scopedSecond.ctx || (name !== 'tools/pre-execute' && name !== 'tools/post-execute')) return
            ownListenerCount += 1
            if (failRegistration && name === `tools/${stage}-execute`) {
              throw new Error(`injected ${stage}-execute registration failure`)
            }
          },
        )
        // A Cordis service method rebound to agent.ctx may register through its
        // underlying service. Instrument that service, not a root-context proxy.
        const rawTools = harness.ctx.tools[Symbol.for('cordis.original')]
        const originalRawGuard = rawTools.guard
        rawTools.guard = function (guard: Parameters<typeof originalGuard>[0]) {
          guardCount += 1
          if (stage === 'guard' && failRegistration) {
            throw new Error('injected guard registration failure')
          }
          const dispose = originalRawGuard.call(this, guard)
          assert.equal(scopeOf(this.ctx), scopedSecond)
          return dispose
        }
        try {
          await assert.rejects(
            dispatch.serial('agent/created', { source: 'startup' }),
            new RegExp(`injected ${stage === 'guard' ? 'guard' : `${stage}-execute`} registration failure`),
          )
          assert.equal(ownListenerCount, stage === 'pre' ? 1 : stage === 'guard' ? 1 : 2,
            `${stage} rollback injects the intended registration attempt`)
          assert.equal(guardCount, stage === 'pre' ? 0 : 1)
          assert.equal(listenerCount(), 0, `${stage} rollback leaves no own listener`)
        } finally {
          failRegistration = false
        }
        session.append('turn/start', { turn: 1 })
        session.append('step/start', { turn: 1, step: 1 })
        registerEcho(secondScope.ctx, 'after_failed_composition', 'ok', executions)
        const failedArgs = { stage: 'before-retry' }
        passed(await call({ ...harness, agent: scopedSecond }, `failed-first-${stage}`, 'after_failed_composition', failedArgs))
        passed(await call({ ...harness, agent: scopedSecond }, `failed-second-${stage}`, 'after_failed_composition', failedArgs))
        assert.equal(executions.filter(name => name === 'after_failed_composition').length, 2,
          'failed composition leaves no guard to deny or defer repeated calls')
        ownListenerCount = 0
        guardCount = 0
        await dispatch.serial('agent/created', { source: 'startup' })
        assert.equal(ownListenerCount, 2)
        assert.equal(guardCount, 1)
        assert.equal(listenerCount(), 2)
        await dispatch.serial('agent/created', { source: 'startup' })
        assert.equal(ownListenerCount, 2, 'reentrant notification shares the live composition')
        assert.equal(guardCount, 1, 'reentrant notification does not add another guard')
        const retryArgs = { stage: 'retry-budget' }
        passed(await call({ ...harness, agent: scopedSecond }, `retry-first-${stage}`, 'after_failed_composition', retryArgs))
        denied(await call({ ...harness, agent: scopedSecond }, `retry-second-${stage}`, 'after_failed_composition', retryArgs), '完全相同参数')
        passed(await call({ ...harness, agent: scopedSecond }, `retry-independent-${stage}`, 'after_failed_composition', { stage: 'independent-arguments' }))
        denied(await call(harness, `primary-after-failure-${stage}`, 'rollback_probe', primaryArgs), '完全相同参数')
        assert.equal(executions.filter(name => name === 'rollback_probe').length, 1,
          'another Agent failure, retry, and disposal do not change primary accounting')
        await Promise.all([
          dispatch.serial('agent/disposed', {}),
          dispatch.serial('agent/disposed', {}),
        ])
        await secondScope.dispose()
        rawTools.guard = originalRawGuard
        harness.ctx.tools.guard = originalGuard
        removeProbe()
        scopeDisposed = true
        assert.equal(listenerCount(), 0)
      })
    }
  })

  await t.test('continues all remaining cleanup when one disposer fails', async (t) => {
    const executions: string[] = []
    const harness = await toolHarness(t, { maxIdentical: 2 })
    registerEcho(harness.ctx, 'cleanup_failure_probe', 'ok', executions)
    const warnings: string[] = []
    const removeExporter = harness.ctx.logger.exporter({
      levels: { 'testlab-tool-guard': 2 },
      export(message) {
        if (message.name === 'testlab-tool-guard' && message.type === 'warn') {
          warnings.push(String(message.args[0]))
        }
      },
    })
    t.after(() => { removeExporter() })
    const rawTools = harness.ctx.tools[Symbol.for('cordis.original')]
    const originalRawGuard = rawTools.guard
    let injected = false
    let guardDisposalFailures = 0
    let postRegistrationProbeEnabled = false
    let postListenerDisposals = 0
    const removePostProbe = harness.ctx.on(
      'internal/listener',
      function (this: Context, name: string, listener: (...args: any[]) => unknown) {
        if (!postRegistrationProbeEnabled || this !== scopedFailed.ctx || name !== 'tools/post-execute') return
        throw new Error('injected post registration with cleanup failure')
      },
    )
    rawTools.guard = function (guard: Parameters<typeof originalRawGuard>[0]) {
      const dispose = originalRawGuard.call(this, guard)
      if (scopeOf(this.ctx) !== scopedFailed) return dispose
      injected = true
      return () => {
        dispose()
        guardDisposalFailures += 1
        throw new Error('injected guard disposal failure')
      }
    }
    const failedAgent = {} as Agent
    let failedScope!: ReturnType<typeof createScope>
    await harness.ctx.plugin(Object.assign((inner: Context) => {
      failedScope = createScope(inner, failedAgent)
    }, { inject: ['tools', 'systemPrompt', 'sessions', 'agents'] }))
    const scopedFailed = Object.assign(failedAgent, {
      ctx: failedScope.ctx,
      session: failedScope.ctx.sessions.create('tool-guard-cleanup-failure'),
    })
    postRegistrationProbeEnabled = true
    const failedListenerCount = () => ['tools/pre-execute', 'tools/post-execute'].flatMap(name =>
      harness.ctx.events._hooks[name] ?? []).filter(hook => hook.ctx === scopedFailed.ctx).length
    await assert.rejects(
      agentEvents(harness.ctx, scopedFailed).serial('agent/created', { source: 'startup' }),
      /injected post registration with cleanup failure/,
    )
    assert.equal(injected, true, 'the intended disposer failure really was armed')
    assert.equal(failedListenerCount(), 0, 'guard disposal failure does not skip either listener')
    assert.equal(guardDisposalFailures, 1, 'the scoped guard disposer itself ran and failed')
    assert.deepEqual(warnings, [
      'Web guard cleanup failed: injected guard disposal failure',
    ])
    removePostProbe()
    postRegistrationProbeEnabled = false
    passed(await call({ ...harness, agent: scopedFailed }, 'after-rollback-1', 'cleanup_failure_probe', { same: true }))
    passed(await call({ ...harness, agent: scopedFailed }, 'after-rollback-2', 'cleanup_failure_probe', { same: true }))
    assert.equal(executions.length, 2)
    const primaryArgs = { cleanup: 'still-enforced' }
    passed(await call(harness, 'before-cleanup-failure', 'cleanup_failure_probe', primaryArgs))
    denied(await call(harness, 'before-cleanup-limit', 'cleanup_failure_probe', primaryArgs), '完全相同参数')
    assert.equal(executions.length, 3, 'the primary Agent budget remains independent after rollback')
    const primaryListenerCount = () => ['tools/pre-execute', 'tools/post-execute'].flatMap(name =>
      harness.ctx.events._hooks[name] ?? []).filter(hook => hook.ctx === harness.agent.ctx).length
    assert.equal(primaryListenerCount(), 2, 'domain composition owns both primary listeners')
    const originalEvents = harness.ctx.events
    const originalUnregister = harness.ctx.events.unregister
    harness.ctx.events.unregister = function (hooks, listener) {
      const disposed = originalUnregister.call(this, hooks, listener)
      if (disposed && hooks === this._hooks['tools/post-execute']) postListenerDisposals += 1
      return disposed
    }
    await harness.domainFiber.dispose()
    await harness.domainFiber.dispose()
    harness.ctx.events.unregister = originalUnregister
    assert.equal(originalEvents.unregister, originalUnregister)
    assert.deepEqual(warnings, [
      'Web guard cleanup failed: injected guard disposal failure',
    ])
    assert.equal(harness.ctx.tools.checkGuards({ agent: harness.agent } as never), undefined)
    assert.equal(postListenerDisposals, 1, 'a single batch removal unregisters the primary post listener once')
    assert.equal(primaryListenerCount(), 0, 'a failed guard disposer does not block primary listener cleanup')
    passed(await call(harness, 'after-cleanup-failure-1', 'cleanup_failure_probe', primaryArgs))
    passed(await call(harness, 'after-cleanup-failure-2', 'cleanup_failure_probe', primaryArgs))
    assert.equal(executions.length, 5)
    registerEcho(harness.ctx, 'cleanup_failure_retry', 'ok', executions)
    await agentEvents(harness.ctx, harness.agent).serial('agent/created', { source: 'startup' })
    passed(await call(harness, 'cleanup-after-domain-unload', 'cleanup_failure_retry', { cleanup: 'domain-is-gone' }))
    assert.equal(executions.length, 6, 'domain unload does not reattach through repeated Agent notices')
    await agentEvents(harness.ctx, scopedFailed).serial('agent/disposed', {})
    await failedScope.dispose()
    assert.equal(failedListenerCount(), 0)
  })

  await t.test('allows the configured number of calls and denies only the next one', async (t) => {
    const executions: string[] = []
    const harness = await toolHarness(t, { maxCallsPerTurn: 2 })
    registerEcho(harness.ctx, 'probe', 'ok', executions)
    passed(await call(harness, 'first', 'probe', { index: 1 }))
    passed(await call(harness, 'second', 'probe', { index: 2 }))
    const third = await call(harness, 'third', 'probe', { index: 3 })
    denied(third, '总量兜底上限 2')
    assert.equal(executions.length, 2)
  })
})

import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { Context } from '@deepseek-ai/cordis'
import { createUserMessage, ToolCallId } from '@deepseek-ai/dsh-llm'
import type {} from '@deepseek-ai/dsh-agent-loop'
import { renderPrompt } from '@deepseek-ai/dsh-system-prompt'
import { SessionId } from '@deepseek-ai/dsh-session'
import { agentEvents, type Agent } from '@deepseek-ai/dsh-agent'
import { defineTool } from '@deepseek-ai/dsh-tools'
import { mountAgentLoopTestDependencies, mountAgentLoopTestHarness } from '@deepseek-ai/dsh-agent-loop-testkit'
import SkillRegistry from '@deepseek-ai/dsh-skill'
import * as testcase from '../src/index.ts'
import { domainRecordSchema } from '../src/contracts.ts'
import { BINDING, createArguments, makeCase, ScriptedAdapter, scriptedText, scriptedToolCall, until } from './fixtures.ts'
import { testConfig } from './config.ts'

describe('Real AgentLoop scoped domain', () => {
  it('runs a model tool call through the public ToolRuntime and binds only the selected Agent', async () => {
    const ctx = new Context()
    await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
    await ctx.plugin(SkillRegistry)
    const requests: string[] = []
    let releaseBridge = (): void => {}
    const bridgeGate = new Promise<void>(resolve => { releaseBridge = resolve })
    const fetcher = async (input: string | URL | Request, init?: RequestInit): Promise<Response> => {
      const body = JSON.parse(String(init?.body)) as { requestId?: string; toolCallId?: string; runId?: string; sessionId?: string; seq?: number }
      if (String(input).endsWith('/v1/domain-events')) {
        assert.equal(init?.method, 'POST')
        assert.equal(init?.signal?.aborted, false)
        assert.equal(init?.headers && new Headers(init.headers).get('Authorization'), 'Bearer test-only-bridge-123')
        assert.equal(body.toolCallId, 'call-loop-1')
        assert.equal(body.runId, BINDING.runId)
        assert.equal(body.sessionId, BINDING.sessionId)
        await bridgeGate
        return new Response(JSON.stringify({
          protocol: 'testlab.domain.v1', accepted: true, runId: body.runId, sessionId: body.sessionId, seq: body.seq,
        }), { headers: { 'Content-Type': 'application/json' } })
      }
      assert.equal(typeof body.requestId, 'string')
      requests.push(body.requestId!)
      return new Response(JSON.stringify({ protocol: 'testlab.provider.v1', requestId: body.requestId, outcome: 'committed', testCase: makeCase() }), { headers: { 'Content-Type': 'application/json' } })
    }
    await ctx.plugin(testcase, testConfig(BINDING, fetcher))
    let handle: Awaited<ReturnType<Context['agents']['create']>> | undefined
    try {
      // The public AgentLoop directly drives the ToolRuntime scheduler in this release.
      // No vendor source, unselected executor, or incompatible npm alpha is substituted.
      await mountAgentLoopTestHarness(ctx)
      handle = await ctx.agents.create({
        sessionId: SessionId(BINDING.sessionId),
        agentOptions: { provider: 'test-only', model: 'test-model' },
      })
      const adapter = new ScriptedAdapter([
        scriptedToolCall('call-loop-1', 'testcase_case_create', createArguments()),
        scriptedText('The explicitly requested case has been saved.'),
      ])
      ctx.llm.registerAdapter(['test-only'], adapter)
      const agent = handle.agent
      const other = await ctx.agentLoop.create(SessionId('other-agent'), { provider: 'test-only', model: 'test-model' })
      assert.equal(other.ctx.tools.get('testcase_case_create'), undefined)
      assert.equal(agent.ctx.tools.get('testcase_case_create', agent)?.name, 'testcase_case_create')
      assert.equal((await ctx.skills.list({ scope: agent })).find(skill => skill.name === 'testcase-design')?.provider, 'testlab-domain-testcase')
      agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Save this explicitly specified case.' }], source: { kind: 'user' } }))
      await until(() => agent.session.snapshotEvents().some(event => event.type === 'tool/result' && event.data.meta !== undefined))
      await agent.whenIdle()
      const result = agent.session.snapshotEvents().find(event => event.type === 'tool/result' && event.data.meta !== undefined)
      assert.equal(result?.type, 'tool/result')
      if (result?.type !== 'tool/result') throw new Error('no native committed result')
      await until(() => requests.length === 1)
      const meta = domainRecordSchema.parse(result.data.meta)
      assert.equal(meta.toolCallId, result.data.message.toolCallId)
      assert.equal(meta.sessionSeq, -1)
      assert.equal(result.seq >= 0, true)
      assert.equal(ctx.sessionProjections.stateOf(agent.session, 'testcase')?.counts.saves, 1)
      const assembled = await ctx.systemPrompt.assemble({ scope: agent })
      assert.match(renderPrompt(assembled), /test-case design specialist/)
      const otherAssembled = await ctx.systemPrompt.assemble({ scope: other })
      assert.doesNotMatch(renderPrompt(otherAssembled), /test-case design specialist/)
      assert.equal((await ctx.skills.list({ scope: other })).some(skill => skill.name === 'testcase-design'), false)
      assert.equal(adapter.requests[0]?.tools?.some(tool => tool.name === 'testcase_case_create'), true)
      releaseBridge()
      await handle.dispose()
      assert.equal(ctx.agents.get(agent.id), undefined)
      assert.equal(ctx.tools.get('testcase_case_create', agent), undefined)
      assert.equal((await ctx.skills.list({ scope: agent })).some(skill => skill.name === 'testcase-design'), false)
      assert.doesNotMatch(renderPrompt(await ctx.systemPrompt.assemble({ scope: other })), /test-case design specialist/)
      assert.equal(other.ctx.tools.get('testcase_case_create', other), undefined)
      assert.equal(requests.length, 1)
    } finally {
      releaseBridge()
      await handle?.dispose()
      await ctx.fiber.dispose()
    }
  })

  it('rolls back same-scope tool conflicts and admits subsequent isolated creation', async () => {
    const ctx = new Context()
    await mountAgentLoopTestDependencies(ctx)
    await ctx.plugin(SkillRegistry)
    const requests: unknown[] = []
    const fetcher = async (_input: string | URL | Request, init?: RequestInit): Promise<Response> => {
      requests.push(init?.body)
      const request = JSON.parse(String(init?.body)) as { requestId: string }
      return new Response(JSON.stringify({
        protocol: 'testlab.provider.v1', requestId: request.requestId,
        outcome: 'committed', testCase: makeCase(),
      }), { headers: { 'Content-Type': 'application/json' } })
    }
    const domain = await ctx.plugin(testcase, testConfig(BINDING, fetcher))
    let rejectedAgent: Agent | undefined
    let handle: Awaited<ReturnType<Context['agents']['create']>> | undefined
    try {
      await mountAgentLoopTestHarness(ctx)
      await assert.rejects(ctx.agents.create({
        sessionId: SessionId(BINDING.sessionId),
        agentOptions: { provider: 'test-only', model: 'test-model' },
        setup: async (agentCtx, agent) => {
          rejectedAgent = agent
          agentCtx.inject(['skills'], scoped => {
            scoped.skills.register({
              name: 'test-only-other-skill', description: 'pre-existing isolated skill',
              content: 'pre-existing isolated skill', source: 'runtime', provider: 'test-conflict',
            })
          })
          agentCtx.systemPrompt.section({
            name: 'test-conflict-prompt', order: 0, text: 'pre-existing prompt',
          })
          agentCtx.tools.register(defineTool({
            name: 'testcase_case_lookup', description: 'pre-existing same-scope conflict', parameters: {},
            output: { schema: { type: 'json' }, render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }] },
            execute: async () => ({ conflict: true }),
          }))
          assert.equal(ctx.tools.get('testcase_case_lookup', agent)?.description, 'pre-existing same-scope conflict')
          // Reentrant duplicate notification must not suppress this real setup's
          // conflict or publish the partially composed Agent.
          await agentEvents(ctx, agent).serial('agent/created', { source: 'startup' })
        },
      }), /tool "testcase_case_lookup" is already registered in this scope/)
      assert.ok(rejectedAgent)
      assert.equal(ctx.agents.get(rejectedAgent.id), undefined)
      assert.equal(ctx.tools.get('testcase_case_create', rejectedAgent), undefined)
      assert.equal((await ctx.skills.list({ scope: rejectedAgent })).some(skill => skill.name === 'testcase-design'), false)
      handle = await ctx.agents.create({
        sessionId: SessionId(BINDING.sessionId),
        agentOptions: { provider: 'test-only', model: 'test-model' },
      })
      const agent = handle.agent
      assert.equal(ctx.agents.get(agent.id), handle.agent)
      await agentEvents(ctx, agent).serial('agent/created', { source: 'startup' })
      assert.equal(agent.ctx.tools.get('testcase_case_create', agent)?.name, 'testcase_case_create')
      await Promise.all([
        agentEvents(ctx, agent).serial('agent/created', { source: 'startup' }),
        agentEvents(ctx, agent).serial('agent/created', { source: 'startup' }),
      ])
      const call = () => agent.ctx.tools.execute({
        callId: ToolCallId('call-registry-disposer'), name: 'testcase_case_create',
        arguments: createArguments(), agent, signal: new AbortController().signal,
      })
      assert.equal((await call()).isError, false)
      const retained = agent.ctx.tools.get('testcase_case_create', agent)
      assert.ok(retained)
      // Directly exercise the retained definition's first authorization gate.
      // The registry-owned execution token is opaque to callers; all remaining
      // identity fields are explicit and scheduler-only methods must not run.
      const executionContext: import('@deepseek-ai/dsh-tools').ToolRunContext = {
        callId: ToolCallId('call-after-domain-dispose'),
        rootCallId: ToolCallId('call-after-domain-dispose'),
        name: 'testcase_case_create',
        arguments: createArguments(),
        agent,
        signal: new AbortController().signal,
        token: Symbol('test-only-execution') as import('@deepseek-ai/dsh-tools').ToolExecutionToken,
        deferContext() { throw new Error('authorization rejection must not defer context') },
        concludeTurn() { throw new Error('authorization rejection must not conclude a turn') },
      }
      await domain.dispose()
      assert.equal(ctx.agents.get(agent.id), handle.agent)
      assert.equal(agent.ctx.tools.get('testcase_case_create', agent), undefined)
      assert.equal((await ctx.skills.list({ scope: agent })).some(skill => skill.name === 'testcase-design'), false)
      assert.equal((await call()).error?.info?.code, 'UNKNOWN_TOOL')
      await assert.rejects(
        retained.execute(createArguments(), executionContext!),
        /permission_denied/,
      )
      assert.equal(requests.length, 1)
    } finally {
      await handle?.dispose()
      await ctx.fiber.dispose()
    }
  })

  it('settles destruction during asynchronous composition without publishing capabilities', async () => {
    const ctx = new Context()
    await mountAgentLoopTestDependencies(ctx)
    await ctx.plugin(SkillRegistry)
    let unblock!: () => void
    const gate = new Promise<void>(resolve => { unblock = resolve })
    let started!: () => void
    const startedGate = new Promise<void>(resolve => { started = resolve })
    // Mount SkillRegistry before the domain. Observe the Agent synchronously
    // before the domain listener begins its own asynchronous composition.
    let observedAgent: Agent | undefined
    let creationError: unknown
    let creationSettled = false
    try {
      ctx.on('agent/created', ({ agent }) => {
        if (agent.session.id === BINDING.sessionId) observedAgent = agent
      })
      await ctx.plugin(testcase, testConfig(BINDING, async () => new Response('{}')))
      await mountAgentLoopTestHarness(ctx)
      await ctx.plugin({
        name: 'test-only-async-skill-catalog',
        inject: ['skills'],
        apply(skillsCtx: Context) {
          skillsCtx.skills.registerProvider(() => ({
            name: 'test-only-gated-provider',
            async list(options) {
              started()
              await gate
              options.signal?.throwIfAborted()
              return { candidates: [], complete: true }
            },
            async get() { return undefined },
          }))
        },
      })
      const owning = await ctx.plugin({
        inject: ['agents'],
        apply: (owner: Context) => {
          void owner.agents.create({
            sessionId: SessionId(BINDING.sessionId),
            agentOptions: { provider: 'test-only', model: 'test-model' },
          }).then(
            () => { creationError = new Error('destroyed in-flight composition must not publish an Agent') },
            error => { creationError = error },
          ).finally(() => { creationSettled = true })
        },
      })
      await startedGate
      await until(() => observedAgent!.ctx.tools.get('testcase_case_create', observedAgent!) !== undefined)
      const disposal = owning.dispose()
      // Opening the provider gate lets the domain wait finish; disposal checks
      // must still revoke its registrations without relying on external events.
      unblock()
      await disposal
      await until(() => creationSettled)
      const agent = observedAgent!
      assert.ok(creationError instanceof Error)
      assert.equal(ctx.agents.get(agent.id), undefined)
      assert.equal(agent.ctx.tools.get('testcase_case_create', agent), undefined)
      assert.equal((await ctx.skills.list({ scope: agent })).some(skill => skill.name === 'testcase-design'), false)
    } finally {
      unblock()
      await ctx.fiber.dispose()
    }
  })

  it('does not inject capabilities into an unbound Agent or fail unrelated creation', async () => {
    const ctx = new Context()
    await mountAgentLoopTestDependencies(ctx)
    await ctx.plugin(SkillRegistry)
    await ctx.plugin(testcase, testConfig())
    try {
      await mountAgentLoopTestHarness(ctx)
      const handle = await ctx.agents.create({
        sessionId: SessionId('deliberately-unbound-session'),
        agentOptions: { provider: 'test-only', model: 'test-model' },
      })
      try {
        const agent = handle.agent
        assert.equal(agent.ctx.tools.get('testcase_case_create', agent), undefined)
        assert.equal(ctx.tools.get('testcase_case_create'), undefined)
        assert.deepEqual(ctx.sessionProjections.stateOf(agent.session, 'testcase'), {
          schema: 'testcase/chat-turn.v1', records: [], latestSaved: null,
          counts: { reads: 0, saves: 0 },
        })
        // The missing handle is the engine-side boundary; direct tool tests
        // separately prove a missing binding cannot reach the Provider.
      } finally {
        await handle.dispose()
      }
    } finally {
      await ctx.fiber.dispose()
    }
  })
})

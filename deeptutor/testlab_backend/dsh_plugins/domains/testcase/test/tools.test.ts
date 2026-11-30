import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { Context } from '@deepseek-ai/cordis'
import ToolRuntime from '@deepseek-ai/dsh-tools'
import SystemPrompt from '@deepseek-ai/dsh-system-prompt'
import { Session, SessionId } from '@deepseek-ai/dsh-session'
import type { Agent } from '@deepseek-ai/dsh-agent'
import { ToolCallId } from '@deepseek-ai/dsh-llm'
import { createTestcaseTools } from '../src/dsh/tools.ts'
import { SessionBindingRegistry } from '../src/runtime.ts'
import type { TestcaseProviderClient } from '../src/provider-client.ts'
import { domainRecordSchema } from '../src/contracts.ts'
import { BINDING, createArguments, makeCase } from './fixtures.ts'

async function setup(providerReply: unknown = makeCase()) {
  const ctx = new Context()
  await ctx.plugin(SystemPrompt, { personaPrefix: '' })
  await ctx.plugin(ToolRuntime)
  const bindings = new SessionBindingRegistry()
  bindings.register(BINDING, 'testlab.runtime.v1')
  const requests: unknown[] = []
  const provider = {
    execute: async (_binding: unknown, operation: string, args: unknown) => {
      requests.push({ operation, args })
      if (providerReply instanceof Error) throw providerReply
      return { outcome: 'committed', testCase: providerReply }
    },
  } as unknown as TestcaseProviderClient
  for (const tool of createTestcaseTools({ bindings, provider, now: () => '2026-11-23T00:00:00Z' })) ctx.tools.register(tool)
  const agent = { session: Session.create(SessionId(BINDING.sessionId)) } as Agent
  return { ctx, agent, requests }
}

async function execute(ctx: Context, agent: Agent, name: string, args: unknown) {
  return ctx.tools.execute({
    callId: ToolCallId('call-1'), name, arguments: args, agent,
    signal: new AbortController().signal,
  })
}

describe('public ToolRuntime testcase tools', () => {
  it('returns a full white-listed canonical value and model-readable content', async () => {
    const { ctx, agent, requests } = await setup()
    const result = await execute(ctx, agent, 'testcase_case_create', createArguments())
    assert.equal(result.isError, false, JSON.stringify(result.error))
    const record = domainRecordSchema.parse(result.value)
    assert.equal(record.eventType, 'testcase/case.saved')
    assert.equal(record.sessionSeq, -1)
    assert.equal(record.toolCallId, 'call-1')
    const text = result.content[0]?.type === 'text' ? result.content[0].text : ''
    assert.match(text, /Saved test case TC-001/)
    assert.deepEqual(result.meta, structuredClone(result.value))
    assert.deepEqual(requests[0], {
      operation: 'testcase.case.create',
      args: createArguments(),
    })
    await ctx.fiber.dispose()
  })

  it('rejects malformed business input before the Provider is called', async () => {
    const { ctx, agent, requests } = await setup()
    const result = await execute(ctx, agent, 'testcase_case_create', { ...createArguments(), test_case_steps: [] })
    assert.equal(result.isError, true)
    assert.match(result.error?.message ?? '', /invalid_input/)
    assert.equal(requests.length, 0)
    await ctx.fiber.dispose()
  })

  it('supports BDD creation without regular steps but not without feature and scenario', async () => {
    const bddCase = makeCase({ template: 'test_case_bdd', feature: 'Form', scenario: 'Open', steps: [] })
    const { ctx, agent, requests } = await setup(bddCase)
    const { test_case_steps: _omitted, ...common } = createArguments()
    const input = { ...common, template: 'test_case_bdd', feature: 'Form', scenario: 'Open' }
    const success = await execute(ctx, agent, 'testcase_case_create', input)
    assert.equal(success.isError, false, JSON.stringify(success.error))
    const failure = await execute(ctx, agent, 'testcase_case_create', { ...input, feature: null })
    assert.equal(failure.isError, true)
    assert.equal(requests.length, 1)
    await ctx.fiber.dispose()
  })

  it('rejects an update without replacement fields or with a changed folder', async () => {
    const { ctx, agent, requests } = await setup()
    const noChange = await execute(ctx, agent, 'testcase_case_update', { id: 'case-1', expected_version: 1 })
    assert.equal(noChange.isError, true, JSON.stringify(noChange))
    const folder = await execute(ctx, agent, 'testcase_case_update', { id: 'case-1', expected_version: 1, name: 'changed', folder_id: 'another' })
    assert.equal(noChange.isError, true)
    assert.equal(folder.isError, true, JSON.stringify(folder.error))
    assert.match(folder.error?.message ?? '', /invalid_input/)
    assert.equal(requests.length, 0)
    await ctx.fiber.dispose()
  })

  it('denies an unbound Agent and an agentless caller', async () => {
    const { ctx } = await setup()
    const other = { session: Session.create(SessionId('other-session')) } as Agent
    const result = await execute(ctx, other, 'testcase_case_lookup', { id: 'case-1' })
    assert.equal(result.isError, true)
    assert.match(result.error?.message ?? '', /permission_denied/)
    const noAgent = await ctx.tools.execute({
      callId: ToolCallId('call-2'), name: 'testcase_case_lookup', arguments: { id: 'case-1' },
      signal: new AbortController().signal,
    })
    assert.equal(noAgent.isError, true)
    await ctx.fiber.dispose()
  })

  it('does not turn a Provider outage into a saved fact', async () => {
    const { ctx, agent } = await setup(new Error('unresolved Provider outcome'))
    const result = await execute(ctx, agent, 'testcase_case_create', createArguments())
    assert.equal(result.isError, true)
    assert.equal(result.value, undefined)
    await ctx.fiber.dispose()
  })
})

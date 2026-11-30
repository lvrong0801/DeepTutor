import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { Context } from '@deepseek-ai/cordis'
import Loader from '@deepseek-ai/cordis-plugin-loader'
import { createUserMessage } from '@deepseek-ai/dsh-llm'
import { SessionId } from '@deepseek-ai/dsh-session'
import { renderPrompt } from '@deepseek-ai/dsh-system-prompt'
import SkillRegistry from '@deepseek-ai/dsh-skill'
import { mountAgentLoopTestDependencies, mountAgentLoopTestHarness } from '@deepseek-ai/dsh-agent-loop-testkit'
import { testConfig } from './config.ts'
import { BINDING, createArguments, makeCase, ScriptedAdapter, scriptedText, scriptedToolCall, until } from './fixtures.ts'

const builtEntry = pathToFileURL(fileURLToPath(new URL('../lib/index.js', import.meta.url))).href

// This suite consumes the built entry, never src or vendor. Run npm run build first.
describe('Official Loader and built tree-external package', () => {
  it('activates the real plugin and isolates its Agent capabilities until entry removal', async () => {
    const ctx = new Context()
    // Native module imports deliberately console.warn on loader import failure;
    // readiness is asserted from the actual entry.fiber.state below, not log text.
    await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
    await ctx.plugin(SkillRegistry)
    await ctx.plugin(Loader)
    let entryId: string | undefined
    let handle: Awaited<ReturnType<Context['agents']['create']>> | undefined
    try {
      const requests: string[] = []
      const bridgeAcks: number[] = []
      entryId = await ctx.loader.create({
        name: builtEntry,
        config: testConfig(BINDING, async (input, init) => {
          const body = JSON.parse(String(init?.body)) as { requestId?: string; runId?: string; sessionId?: string; seq?: number }
          if (String(input).endsWith('/v1/domain-events')) {
            bridgeAcks.push(body.seq!)
            return new Response(JSON.stringify({
              protocol: 'testlab.domain.v1', accepted: true, runId: body.runId, sessionId: body.sessionId, seq: body.seq,
            }), { headers: { 'Content-Type': 'application/json' } })
          }
          requests.push(body.requestId!)
          return new Response(JSON.stringify({ protocol: 'testlab.provider.v1', requestId: body.requestId, outcome: 'committed', testCase: makeCase() }), { headers: { 'Content-Type': 'application/json' } })
        }),
      })
      await ctx.loader.await()
      const entry = ctx.loader.resolve(entryId)
      assert.ok(entryId.length > 0)
      assert.ok(entry.fiber !== undefined, 'import or apply failure is not activation')
      await entry.fiber.await()
      // Cordis declares FiberState as a const enum: it has no runtime export.
      const ACTIVE = 2
      assert.equal(entry.fiber.state, ACTIVE, `Expected ACTIVE native Loader fiber, state=${entry.fiber.state}`)
      assert.equal(ctx.loader.locate(entry.fiber), entryId)
      const namespace = entry.moduleNamespace as Record<string, unknown>
      assert.equal(namespace.name, 'testlab-domain-testcase')
      assert.equal(typeof namespace.apply, 'function')
      assert.equal('default' in namespace, false, 'default would collapse the namespace plugin')
      await mountAgentLoopTestHarness(ctx)
      handle = await ctx.agents.create({
        sessionId: SessionId(BINDING.sessionId),
        agentOptions: { provider: 'test-only', model: 'test-model' },
      })
      const adapter = new ScriptedAdapter([
        scriptedToolCall('call-loader-1', 'testcase_case_create', createArguments()),
        scriptedText('Saved through the built Loader entry.'),
      ])
      ctx.llm.registerAdapter(['test-only'], adapter)
      const agent = handle.agent
      const other = await ctx.agentLoop.create(SessionId('other-loader-agent'), { provider: 'test-only', model: 'test-model' })
      assert.equal(other.ctx.tools.get('testcase_case_create'), undefined)
      assert.equal(agent.ctx.tools.get('testcase_case_create', agent)?.name, 'testcase_case_create')
      assert.match(renderPrompt(await ctx.systemPrompt.assemble({ scope: agent })), /test-case design specialist/)
      assert.doesNotMatch(renderPrompt(await ctx.systemPrompt.assemble({ scope: other })), /test-case design specialist/)
      assert.equal((await ctx.skills.list({ scope: agent })).some(skill => skill.name === 'testcase-design' && skill.provider === 'testlab-domain-testcase'), true)
      assert.equal((await ctx.skills.list({ scope: other })).some(skill => skill.name === 'testcase-design'), false)
      agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Save this explicitly specified case.' }], source: { kind: 'user' } }))
      await until(() => agent.session.snapshotEvents().some(event => event.type === 'tool/result' && event.data.meta !== undefined))
      await agent.whenIdle()
      const result = agent.session.snapshotEvents().find(event => event.type === 'tool/result' && event.data.meta !== undefined)
      assert.equal(result?.type, 'tool/result')
      if (result?.type !== 'tool/result') throw new Error('No committed built-plugin tool result')
      assert.equal(result.data.message.isError, false)
      assert.equal(result.data.message.toolCallId, 'call-loader-1')
      assert.equal(ctx.sessionProjections.stateOf(agent.session, 'testcase')?.counts.saves, 1)
      assert.equal(requests.length, 1)
      await handle.dispose()
      handle = undefined
      ctx.loader.remove(entryId)
      await ctx.loader.await()
      assert.throws(() => ctx.loader.resolve(entryId!), /cannot resolve entry/)
      assert.equal(ctx.agents.get(agent.id), undefined)
      assert.equal(other.ctx.tools.get('testcase_case_create', other), undefined)
      assert.equal((await ctx.skills.list({ scope: other })).some(skill => skill.name === 'testcase-design'), false)
      assert.doesNotMatch(renderPrompt(await ctx.systemPrompt.assemble({ scope: other })), /test-case design specialist/)
      assert.equal(ctx.sessionProjections.stateOf(other.session, 'testcase'), undefined)
      console.log('built Loader evidence', {
        entry: entryId, state: 'ACTIVE', toolCallId: result.data.message.toolCallId,
        providerRequests: requests.length, bridgeAcks, scopedAgent: agent.session.id,
        unboundTools: other.ctx.tools.get('testcase_case_create') === undefined, removed: true,
      })
    } finally {
      await handle?.dispose()
      if (entryId !== undefined) {
        try { ctx.loader.remove(entryId) } catch { /* Failed activation may have no entry fiber. */ }
      }
      await ctx.fiber.dispose()
    }
  })

  it('does not mistake an import failure for an activated Entry', async () => {
    const ctx = new Context()
    await ctx.plugin(Loader)
    try {
      const id = await ctx.loader.create({ name: pathToFileURL(fileURLToPath(new URL('../lib/not-present.js', import.meta.url))).href })
      await ctx.loader.await()
      assert.equal(ctx.loader.resolve(id).fiber, undefined)
      assert.throws(() => ctx.loader.resolve('not-created'), /cannot resolve entry/)
    } finally {
      await ctx.fiber.dispose()
    }
  })
})

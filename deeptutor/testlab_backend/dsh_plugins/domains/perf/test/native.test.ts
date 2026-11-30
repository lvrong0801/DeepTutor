import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const ROOT = fileURLToPath(new URL('../../../../../../', import.meta.url))
async function hostImport(path: string): Promise<any> {
  return import(pathToFileURL(ROOT + '/vendor/deepseek-harness/' + path).href)
}
const { Context } = await hostImport('apps/cli/node_modules/@deepseek-ai/cordis/lib/index.js')
const { SessionId } = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-session/lib/index.js')
const { createUserMessage } = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-llm/lib/index.js')
const { mountAgentLoopTestDependencies, mountAgentLoopTestHarness } = await import(new URL('../node_modules/@deepseek-ai/dsh-agent-loop-testkit/lib/index.js', import.meta.url).href)
const { LocalAdapter, scriptedToolCall, scriptedText, until } = await import('./support.ts')
const plugin = await import(process.env.TESTLAB_PERF_BINDING_ENTRY ?? new URL('../src/index.ts', import.meta.url).href)

test('bounded plan creation is rooted, sharded and projected without production traffic', { timeout: 20_000 }, async () => {
  const outputRoot = join(ROOT, 'data/tmp/perf-domain-tests', `run-${crypto.randomUUID()}`)
  await mkdir(outputRoot, { recursive: true })
  const configFile = join(outputRoot, 'binding.json')
  await writeFile(configFile, JSON.stringify({
    protocol: 'testlab.perf.runtime.v1', runId: 'local-perf-root',
    projectId: 'local-project', userId: 'local-user', sessionId: 'session-perf-live',
    modelId: 'Kimi-K3', keyCount: 1, runner: 'aliyun-pressure-host',
    tiers: [64, 128, 129, 64, 1], purpose: 'baseline', outputRoot, durationSeconds: 180,
  }))
  const ctx = new Context()
  let handle: any
  try {
    await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
    await ctx.plugin(plugin, { configFile })
    await mountAgentLoopTestHarness(ctx)
    handle = await ctx.agents.create({
      sessionId: SessionId('session-perf-live'), agentOptions: { provider: 'test-only', model: 'test-model' },
    })
    const other = await ctx.agentLoop.create(SessionId('other-perf-session'), { provider: 'test-only', model: 'test-model' })
    assert.equal(other.ctx.tools.get('testlab_perf_plan_create'), undefined)
    const adapter = new LocalAdapter([
      scriptedToolCall('perf-plan', 'testlab_perf_plan_create', {}),
      scriptedText('Plan created.'),
    ])
    ctx.llm.registerAdapter(['test-only'], adapter)
    handle.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Create the bounded plan only.' }], source: { kind: 'user' } }))
    await until(() => handle.agent.session.snapshotEvents().some((event: any) => event.type === 'tool/result' && event.data.meta !== undefined))
    await handle.agent.whenIdle()
    const result = handle.agent.session.snapshotEvents().find((event: any) => event.type === 'tool/result' && event.data.meta !== undefined)
    assert.equal(result.data.message.isError, false)
    assert.equal(result.data.meta.cap, 64)
    assert.equal(result.data.meta.tiers.length, 2)
    assert.deepEqual(result.data.meta.tiers.map((tier: any) => tier.concurrency), [1, 64])
    assert.deepEqual(result.data.meta.tiers[1].shards, [64])
    assert.equal(result.data.meta.view.mode, 'plan_only')
    assert.equal(ctx.sessionProjections.stateOf(handle.agent.session, 'perf-plans').plans, 1)
    const stored = JSON.parse(await readFile(join(outputRoot, 'perf-plan.json'), 'utf8'))
    assert.equal(stored.cap, 64)
    assert.equal(stored.view.remoteExecution, false)
    await handle.dispose()
    assert.equal(handle.agent.ctx.tools.get('testlab_perf_plan_create', handle.agent), undefined)
  } finally {
    await handle?.dispose()
    await ctx.fiber.dispose()
  }
})

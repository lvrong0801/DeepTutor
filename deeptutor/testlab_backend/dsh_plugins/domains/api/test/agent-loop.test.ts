import test from 'node:test'
import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { mkdir, writeFile } from 'node:fs/promises'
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
const plugin = await import(process.env.TESTLAB_API_BINDING_ENTRY ?? new URL('../src/index.ts', import.meta.url).href)

test('real AgentLoop drives only the bound HTTP capability and native projection', { timeout: 20_000 }, async () => {
  let requestCount = 0
  const server = createServer((_req, res) => {
    requestCount += 1
    res.writeHead(200, { 'Content-Type': 'application/json' })
    res.end(JSON.stringify({ status: 'ready' }))
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  if (typeof address !== 'object' || address === null) throw new Error('expected loopback port')
  const origin = `http://127.0.0.1:${address.port}`
  const path = `/api-loop-${crypto.randomUUID()}`
  const configFile = join(ROOT, 'data/tmp/api-domain-tests', `${path.slice(1)}.json`)
  const binding = {
    protocol: 'testlab.api.runtime.v1', runId: 'run-api-loop',
    projectId: 'local-project', userId: 'local-user', sessionId: 'session-api-live',
    auditFile: join(ROOT, 'data/tmp/api-domain-tests', path.slice(1), 'audit.jsonl'),
    targets: [{ origin, pathPrefix: '/', methods: ['GET'] }],
    timeoutMs: 2000, responseMaxBytes: 2048, maxConcurrent: 1,
  }
  const ctx = new Context()
  let handle: any
  try {
    await mkdir(dirname(configFile), { recursive: true })
    await writeFile(configFile, JSON.stringify(binding))
    await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
    await ctx.plugin(plugin, { configFile })
    await mountAgentLoopTestHarness(ctx)
    handle = await ctx.agents.create({
      sessionId: SessionId('session-api-live'), agentOptions: { provider: 'test-only', model: 'test-model' },
    })
    const other = await ctx.agentLoop.create(SessionId('unbound-api-session'), { provider: 'test-only', model: 'test-model' })
    assert.equal(other.ctx.tools.get('testlab_api_http_request'), undefined)
    const adapter = new LocalAdapter([
      scriptedToolCall('api-loop-health', 'testlab_api_http_request', { method: 'GET', url: `${origin}/health` }),
      scriptedText('API request completed.'),
    ])
    ctx.llm.registerAdapter(['test-only'], adapter)
    handle.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Call the authorized loopback endpoint.' }], source: { kind: 'user' } }))
    await until(() => handle.agent.session.snapshotEvents().some((event: any) => event.type === 'tool/result' && event.data.meta !== undefined))
    await handle.agent.whenIdle()
    const event = handle.agent.session.snapshotEvents().find((event: any) => event.type === 'tool/result' && event.data.meta !== undefined)
    assert.equal(event.data.message.isError, false)
    assert.equal(event.data.meta.toolCallId, 'api-loop-health')
    assert.equal(event.data.meta.statusCode, 200)
    assert.equal(event.data.meta.body.status, 'ready')
    assert.equal(requestCount, 1)
    assert.equal(ctx.sessionProjections.stateOf(handle.agent.session, 'api-test').requests.length, 1)
    await handle.dispose()
    assert.equal(ctx.agents.get(handle.agent.id), undefined)
    assert.equal(handle.agent.ctx.tools.get('testlab_api_http_request', handle.agent), undefined)
  } finally {
    await handle?.dispose()
    await ctx.fiber.dispose()
    server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
  }
})

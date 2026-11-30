import test from 'node:test'
import assert from 'node:assert/strict'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import { mkdir, readFile, readdir, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const ROOT = fileURLToPath(new URL('../../../../../../', import.meta.url))
async function hostImport(path: string): Promise<any> {
  return import(pathToFileURL(resolve(ROOT, 'vendor/deepseek-harness', path)).href)
}
const { Context } = await hostImport('apps/cli/node_modules/@deepseek-ai/cordis/lib/index.js')
const SessionStore = (await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-session/lib/index.js')).default
const Projection = (await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-session-projection/lib/index.js')).default
const SystemPrompt = (await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-system-prompt/lib/index.js')).default
const ToolRuntime = (await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-tools/lib/index.js')).default
const NativeToolExecutor = await hostImport('packages/core/tool-executor-native/lib/index.js')
const AgentRegistry = (await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-agent/lib/index.js')).default
const { agentEvents } = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-agent/lib/index.js')
const { createScope } = await hostImport('packages/core/scope/lib/index.js')
const { executeModelToolFixture } = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-tool-testkit/lib/index.js')
const { ToolCallId } = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-llm/lib/index.js')
const plugin = await import('../src/index.ts')

const API_ROOT = resolve('data/tmp/api-domain-tests')
await mkdir(API_ROOT, { recursive: true })

async function fixture(target: { pathPrefix?: string; extraPaths?: string[] } = {}) {
  const prefix = resolve(API_ROOT, `run-${crypto.randomUUID()}`)
  await mkdir(prefix, { recursive: true })
  const configuration = {
    protocol: 'testlab.api.runtime.v1', runId: 'run-local-api-validation',
    projectId: 'local-test-project', userId: 'local-test-user', sessionId: 'session-local-api',
    auditFile: join(prefix, 'audit.jsonl'),
    targets: [] as unknown[], timeoutMs: 3000, responseMaxBytes: 4096, maxConcurrent: 2,
  }
  let requests = 0
  let slowStarted!: () => void
  const slowReached = new Promise<void>(resolve => { slowStarted = resolve })
  const server = createServer(async (req: IncomingMessage, res: ServerResponse) => {
    requests += 1
    if (req.url?.startsWith('/health')) {
      res.writeHead(200, { 'Content-Type': 'application/json', 'Set-Cookie': 'not-forwarded', 'X-Request-Id': 'native-api' })
      res.end(JSON.stringify({ status: 'ready', token: 'synthetic-not-secret' }))
    } else if (req.url === '/echo') {
      const chunks: Buffer[] = []
      for await (const chunk of req) chunks.push(chunk)
      res.writeHead(200, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ method: req.method, body: chunks.join('') }))
    } else if (req.url === '/redirect') {
      res.writeHead(307, { Location: 'http://example.com/unreachable' })
      res.end()
    } else if (req.url === '/large') {
      res.writeHead(200, { 'Content-Type': 'text/plain' })
      res.end('x'.repeat(16_384))
    } else if (req.url === '/slow') {
      // Deliberately leave this request unfinished; dispose must cancel it.
      slowStarted()
    } else {
      res.writeHead(404, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ error: 'not-found' }))
    }
  })
  await new Promise<void>((done, fail) => {
    server.once('error', fail)
    server.listen(0, '127.0.0.1', () => done())
  })
  const address = server.address()
  if (typeof address !== 'object' || address === null) throw new Error('loopback has no address')
  const origin = `http://127.0.0.1:${address.port}`
  configuration.targets = [{ origin, pathPrefix: target.pathPrefix ?? '/', methods: ['GET', 'POST'] }]
  for (const path of target.extraPaths ?? []) {
    configuration.targets.push({ origin, pathPrefix: path, methods: ['GET', 'POST'] })
  }
  const configFile = join(prefix, 'runtime.json')
  await writeFile(configFile, JSON.stringify(configuration))
  const ctx = new Context()
  await ctx.plugin(SessionStore)
  await ctx.plugin(Projection)
  await ctx.plugin(SystemPrompt)
  await ctx.plugin(ToolRuntime)
  await ctx.plugin(NativeToolExecutor)
  await ctx.plugin(AgentRegistry)
  await ctx.plugin(plugin, { configFile })
  const agent: any = {}
  let scope: any
  await ctx.plugin(Object.assign((inner: any) => { scope = createScope(inner, agent) }, {
    inject: ['tools', 'systemPrompt', 'sessions', 'agents'],
  }))
  const session = scope.ctx.sessions.create('session-local-api')
  Object.assign(agent, { id: session.id, ctx: scope.ctx, session })
  await ctx.agents.register(agent)
  session.append('turn/start', { turn: 1 })
  session.append('step/start', { turn: 1, step: 1 })
  const signal = new AbortController().signal
  const invoke = async (args: object, id = `call-${crypto.randomUUID()}`) => {
    const toolSet = await ctx.tools.resolve({ agent, modelSelection: { provider: 'mock', model: 'mock' }, signal })
    try {
      return await executeModelToolFixture(ctx, { signal, callId: ToolCallId(id), name: 'testlab_api_http_request', arguments: args, agent, toolSet })
    } finally {
      await toolSet.dispose()
    }
  }
  const close = async () => {
    await agentEvents(ctx, agent).serial('agent/disposed', {})
    await scope.dispose()
    await ctx.fiber.dispose()
    server.closeAllConnections()
    await new Promise<void>(done => server.close(() => done()))
  }
  return { ctx, agent, session, origin, prefix, invoke, close, requests: () => requests, slowReached }
}

function textOf(result: any): string {
  return (result.content ?? []).map((block: any) => block.text ?? '').join('\n')
}

test('real DSH tool execution and projection preserve API results without sensitive headers', async () => {
  const local = await fixture()
  try {
    const response = await local.invoke({ method: 'GET', url: `${local.origin}/health` }, 'native-health-call')
    assert.equal(response.isError, false, textOf(response))
    const metadata = JSON.parse(textOf(response))
    assert.equal(metadata.statusCode, 200)
    assert.equal(metadata.body.status, 'ready')
    assert.equal(metadata.body.token, '[REDACTED]')
    assert.equal(metadata.headers['set-cookie'], undefined)
    assert.equal(metadata.headers['x-request-id'], 'native-api')
    // Full AgentLoop projection evidence is kept in agent-loop.test.ts.
    const post = await local.invoke({ method: 'POST', url: `${local.origin}/echo`, body: { case: 'POST_EXPECTED' } }, 'native-post-call')
    assert.equal(post.isError, false)
    assert.equal(JSON.parse(textOf(post)).body.method, 'POST')
    const audits = await readdir(local.prefix)
    assert.equal(audits.filter(name => name.endsWith('.jsonl')).length, 2)
    assert.equal(local.requests(), 2)
    const files = await readdir(local.prefix)
    assert.equal(files.filter(name => name.endsWith('.jsonl')).length, 2)
    let audit = ''
    for (const name of files.filter(name => name.endsWith('.jsonl'))) {
      const content = await readFile(join(local.prefix, name), 'utf8')
      if (JSON.parse(content).toolCallId === 'native-health-call') audit = content
    }
    assert.match(audit, /"sourceOfTruth":"actual_http"/)
    assert.doesNotMatch(audit, /synthetic-not-secret/)
  } finally {
    await local.close()
  }
})

test('unbound targets, credentials, redirects and response limits fail closed before execution', async () => {
  const local = await fixture({ pathPrefix: '/health', extraPaths: ['/redirect', '/large'] })
  try {
    const otherAgent: any = { session: { id: 'another-session', ctx: local.agent.ctx }, ctx: local.agent.ctx }
    const otherToolset = await local.ctx.tools.resolve({ agent: otherAgent, modelSelection: { provider: 'mock', model: 'mock' }, signal: new AbortController().signal })
    const mismatch = await executeModelToolFixture(local.ctx, { callId: 'mismatch' as any, name: 'testlab_api_http_request', arguments: { method: 'GET', url: `${local.origin}/health` }, agent: otherAgent, toolSet: otherToolset, signal: new AbortController().signal })
    await otherToolset.dispose()
    assert.equal(mismatch.isError, true)
    assert.match(textOf(mismatch), /unknown tool/)
    for (const raw of [
      { method: 'DELETE', url: `${local.origin}/health` },
      { method: 'GET', url: 'http://127.0.0.1:1/unbound' },
      { method: 'GET', url: `${local.origin}/health-evil` },
      { method: 'GET', url: `${local.origin}/health`, headers: { Authorization: 'synthetic-test-header' } },
    ]) {
      const result = await local.invoke(raw)
      assert.equal(result.isError, true, JSON.stringify(raw))
    }
    const redirected = await local.invoke({ method: 'GET', url: `${local.origin}/redirect` })
    assert.equal(redirected.isError, true)
    assert.match(textOf(redirected), /redirect_denied/)
    const large = await local.invoke({ method: 'GET', url: `${local.origin}/large` })
    assert.equal(large.isError, true)
    assert.match(textOf(large), /too_large/)
    assert.equal(local.requests(), 2, 'only redirect and oversized GET execute; invalid requests never leave the plugin')
    assert.equal((await readdir(local.prefix)).filter(name => name.endsWith('.jsonl')).length, 0)
  } finally {
    await local.close()
  }
})

test('dispose aborts a real in-flight HTTP call and lets Node exit normally', { timeout: 15_000 }, async () => {
  const local = await fixture()
  try {
    const pending = local.invoke({ method: 'GET', url: `${local.origin}/slow` }, 'slow-native-call')
    await local.slowReached
    const result = await Promise.race([
      pending,
      (async () => { await local.close(); throw new Error('dispose did not cancel the in-flight request') })(),
    ])
    assert.equal(result.isError, true, textOf(result))
    assert.doesNotMatch(textOf(result), /http_response/)
  } finally {
    await local.close()
  }
})

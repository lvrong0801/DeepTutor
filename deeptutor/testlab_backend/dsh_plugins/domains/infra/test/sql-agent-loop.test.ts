import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { fileURLToPath, pathToFileURL } from 'node:url'
const ROOT = fileURLToPath(new URL('../../../../../../', import.meta.url))
async function hostImport(path: string): Promise<any> { return import(pathToFileURL(ROOT + '/vendor/deepseek-harness/' + path).href) }
const { Context } = await hostImport('apps/cli/node_modules/@deepseek-ai/cordis/lib/index.js')
const { SessionId } = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-session/lib/index.js')
const { createUserMessage } = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-llm/lib/index.js')
const mcpClient = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-mcp-client/lib/index.js')
const { mountAgentLoopTestDependencies, mountAgentLoopTestHarness } = await import(new URL('../node_modules/@deepseek-ai/dsh-agent-loop-testkit/lib/index.js', import.meta.url).href)
const { LocalAdapter, toolCall, text, until } = await import('./support.ts')
const plugin = await import(process.env.TESTLAB_INFRA_BINDING_ENTRY ?? new URL('../src/index.ts', import.meta.url).href)

test('original SQLite query yields a native projection and rejects writes', {
  timeout: 30_000,
  skip: !process.env.TESTLAB_INFRA_CONFIG || !process.env.TESTLAB_INFRA_MCP_URL || !process.env.TESTLAB_INFRA_EVIDENCE,
}, async () => {
  const binding = JSON.parse(await readFile(process.env.TESTLAB_INFRA_CONFIG!, 'utf8'))
  const ctx = new Context()
  let handle: any
  try {
    await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
    await ctx.plugin(plugin, { configFile: process.env.TESTLAB_INFRA_CONFIG })
    await ctx.plugin(mcpClient, {
      transport: 'streamable-http', serverName: 'testlab_infra', url: process.env.TESTLAB_INFRA_MCP_URL,
      enabledTools: ['run_sql_query'], toolCallTimeoutMs: 15_000,
      failOnStartupError: true, reconnect: { enabled: false },
    })
    await mountAgentLoopTestHarness(ctx)
    handle = await ctx.agents.create({ sessionId: SessionId(binding.sessionId), agentOptions: { provider: 'test-only', model: 'test-model' } })
    ctx.llm.registerAdapter(['test-only'], new LocalAdapter([
      toolCall('read-only', { project_identifier: binding.projectId, target_name: binding.targetName, sql: 'SELECT 41 + 1 AS answer', write: false }),
      toolCall('write', { project_identifier: binding.projectId, target_name: binding.targetName, sql: 'DELETE FROM seed', write: true }),
      text('Actual query completed; write rejected.'),
    ]))
    handle.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Query only the bound target.' }], source: { kind: 'user' } }))
    await until(() => handle.agent.session.snapshotEvents().some((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'write'))
    await handle.agent.whenIdle()
    const events = handle.agent.session.snapshotEvents()
    const result = events.find((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'read-only')
    const denied = events.find((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'write')
    assert.equal(result.data.message.isError, false, JSON.stringify(result.data.message))
    assert.equal(denied.data.message.isError, true)
    const actual = JSON.parse(JSON.parse(result.data.message.content[0].text).result)
    assert.equal(actual.success, true, JSON.stringify(actual))
    assert.equal(actual.row_count, 1)
    assert.deepEqual(actual.rows[0], [42])
    const projection = ctx.sessionProjections.stateOf(handle.agent.session, 'infra-sql-results')
    assert.equal(projection.results.length, 1)
    assert.equal(projection.results[0].outcome, 'completed')
    assert.equal(projection.results[0].rowCount, 1)
    assert.deepEqual(projection.results[0].columns, ['answer'])
    await writeFile(process.env.TESTLAB_INFRA_EVIDENCE!, JSON.stringify({
      outcome: 'completed', rowCount: 1, answer: actual.rows[0][0],
      targetId: binding.targetId, guardRejected: true, model: 'scripted-adapter',
      businessTool: 'mcp__testlab_infra__run_sql_query',
    }, null, 2))
    await handle.dispose()
  } finally {
    await handle?.dispose()
    await ctx.fiber.dispose()
  }
})

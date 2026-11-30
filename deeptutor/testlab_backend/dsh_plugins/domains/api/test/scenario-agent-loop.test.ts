import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { fileURLToPath, pathToFileURL } from 'node:url'

const ROOT = fileURLToPath(new URL('../../../../../../', import.meta.url))
async function hostImport(path: string): Promise<any> {
  return import(pathToFileURL(ROOT + '/vendor/deepseek-harness/' + path).href)
}
const { Context } = await hostImport('apps/cli/node_modules/@deepseek-ai/cordis/lib/index.js')
const { SessionId } = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-session/lib/index.js')
const { createUserMessage } = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-llm/lib/index.js')
const mcpClient = await hostImport('apps/cli/node_modules/@deepseek-ai/dsh-mcp-client/lib/index.js')
const { mountAgentLoopTestDependencies, mountAgentLoopTestHarness } = await import(new URL('../node_modules/@deepseek-ai/dsh-agent-loop-testkit/lib/index.js', import.meta.url).href)
const { LocalAdapter, scriptedToolCall, scriptedText, until } = await import('./support.ts')
const plugin = await import(process.env.TESTLAB_API_BINDING_ENTRY ?? new URL('../src/index.ts', import.meta.url).href)

/** The only HTTP test target and database belong to the owning Python fixture. */
test('AgentLoop invokes the existing scenario tool through real MCP and projects its actual run', {
  timeout: 45_000,
  skip: !process.env.TESTLAB_API_SCENARIO_CONFIG || !process.env.TESTLAB_API_MCP_URL
    || !process.env.TESTLAB_API_SCENARIO_ID || !process.env.TESTLAB_API_BASE_URL || !process.env.TESTLAB_API_EVIDENCE,
}, async () => {
  const configFile = process.env.TESTLAB_API_SCENARIO_CONFIG
  const mcpUrl = process.env.TESTLAB_API_MCP_URL
  const scenarioId = process.env.TESTLAB_API_SCENARIO_ID
  const baseUrl = process.env.TESTLAB_API_BASE_URL
  const evidenceFile = process.env.TESTLAB_API_EVIDENCE
  assert.ok(configFile && mcpUrl && scenarioId && baseUrl && evidenceFile)
  const binding = JSON.parse(await readFile(configFile, 'utf8'))
  const sessionId = binding.sessionId as string
  const scenarioCallId = 'existing-api-scenario-call'
  const deniedCallId = 'unbound-api-scenario-call'
  const ctx = new Context()
  let handle: any
  try {
    await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
    await ctx.plugin(plugin, { configFile })
    await ctx.plugin(mcpClient, {
      transport: 'streamable-http', serverName: 'testlab_api', url: mcpUrl,
      enabledTools: ['execute_scenario'], toolCallTimeoutMs: 30_000,
      failOnStartupError: true, reconnect: { enabled: false },
    })
    await mountAgentLoopTestHarness(ctx)
    handle = await ctx.agents.create({
      sessionId: SessionId(sessionId),
      agentOptions: { provider: 'test-only', model: 'test-model' },
    })
    const adapter = new LocalAdapter([
      scriptedToolCall(scenarioCallId, 'mcp__testlab_api__execute_scenario', {
        scenario_id: scenarioId, variables: {}, base_url: baseUrl,
      }),
      scriptedToolCall(deniedCallId, 'mcp__testlab_api__execute_scenario', {
        scenario_id: '00000000-0000-4000-8000-000000000000', variables: {}, base_url: baseUrl,
      }),
      scriptedText('Existing API scenario completed; an unbound call was rejected.'),
    ])
    ctx.llm.registerAdapter(['test-only'], adapter)
    handle.agent.followup(createUserMessage({
      content: [{ type: 'text', text: 'Execute the existing bound API scenario.' }],
      source: { kind: 'user' },
    }))
    await until(() => handle.agent.session.snapshotEvents().some((event: any) => event.type === 'tool/result'
      && event.data.message.toolCallId === deniedCallId))
    await handle.agent.whenIdle()
    const events = handle.agent.session.snapshotEvents()
    await writeFile(evidenceFile.replace(/\.json$/, '.session.json'), JSON.stringify(events, null, 2))
    const result = events.find((event: any) => event.type === 'tool/result'
      && event.data.message.toolCallId === scenarioCallId)
    const denied = events.find((event: any) => event.type === 'tool/result'
      && event.data.message.toolCallId === deniedCallId)
    assert.ok(denied, 'the native pre-execute guard must produce a denied tool result')
    assert.equal(denied.data.message.isError, true, JSON.stringify(denied.data))
    assert.match(denied.data.message.content.map((block: any) => block.text ?? '').join('\n'), /trusted binding/)
    assert.equal(result.data.message.isError, false, JSON.stringify(result.data.message))
    assert.equal(result.data.message.toolCallId, scenarioCallId)
    const text = result.data.message.content.filter((block: any) => block.type === 'text')
      .map((block: any) => block.text).join('\n')
    const envelope = JSON.parse(text)
    const nested = typeof envelope.result === 'string' ? JSON.parse(envelope.result) : envelope
    assert.equal(envelope.success, true)
    assert.equal(nested.data.status, 'completed')
    const runId = nested.data.run_id as string
    const projected = ctx.sessionProjections.stateOf(handle.agent.session, 'api-scenarios')
    assert.equal(projected.runs.length, 1, JSON.stringify({ result: result.data, events }))
    assert.equal(projected.runs[0].runId, runId)
    assert.equal(projected.runs[0].scenarioId, scenarioId)
    assert.equal(projected.runs[0].projectId, binding.projectId)
    assert.equal(projected.runs[0].toolCallId, scenarioCallId)
    assert.equal(projected.runs[0].passedSteps, 1)
    assert.equal(projected.runs[0].failedSteps, 0)
    assert.equal(projected.runs[0].steps[0].status, 'passed')
    await writeFile(evidenceFile, JSON.stringify({
      runId, status: projected.runs[0].status,
      steps: projected.runs[0].steps, toolCallId: scenarioCallId,
      guardRejected: true,
      model: 'scripted-adapter', businessTool: 'mcp__testlab_api__execute_scenario',
    }, null, 2))
    console.error('EXISTING_API_SCENARIO_AGENT_DISPOSE_VALIDATING')
    await handle.dispose()
    assert.equal(ctx.agents.get(handle.agent.id), undefined)
    assert.equal(handle.agent.ctx.tools.get('testlab_api_http_request', handle.agent), undefined)
  } catch (error) {
    console.error('EXISTING_API_SCENARIO_ERROR', error)
    throw error
  } finally {
    console.error('EXISTING_API_SCENARIO_AGENT_DISPOSE_START')
    await handle?.dispose()
    console.error('EXISTING_API_SCENARIO_CONTEXT_DISPOSE_START')
    await ctx.fiber.dispose()
    console.error('EXISTING_API_SCENARIO_CONTEXT_DISPOSED')
  }
})

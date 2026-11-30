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
const { LocalAdapter, scriptedToolCall, scriptedText, until } = await import('./support.ts')
const plugin = await import(process.env.TESTLAB_ANDROID_BINDING_ENTRY ?? new URL('../src/index.ts', import.meta.url).href)

test('the original Android parent-run is final in DSH and another scenario is denied', {
  timeout: 60_000,
  skip: !process.env.TESTLAB_ANDROID_SCENARIO_CONFIG || !process.env.TESTLAB_ANDROID_MCP_URL || !process.env.TESTLAB_ANDROID_SCENARIO_EVIDENCE,
}, async () => {
  const binding = JSON.parse(await readFile(process.env.TESTLAB_ANDROID_SCENARIO_CONFIG!, 'utf8'))
  const ctx = new Context()
  let handle: any
  try {
    await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
    await ctx.plugin(plugin, { configFile: process.env.TESTLAB_ANDROID_SCENARIO_CONFIG })
    await ctx.plugin(mcpClient, {
      transport: 'streamable-http', serverName: 'testlab_android', url: process.env.TESTLAB_ANDROID_MCP_URL,
      enabledTools: ['execute_android_script', 'execute_android_scenario'], toolCallTimeoutMs: 45_000,
      failOnStartupError: true, reconnect: { enabled: false },
    })
    await mountAgentLoopTestHarness(ctx)
    handle = await ctx.agents.create({ sessionId: SessionId(binding.sessionId), agentOptions: { provider: 'test-only', model: 'test-model' } })
    ctx.llm.registerAdapter(['test-only'], new LocalAdapter([
      scriptedToolCall('scenario', 'mcp__testlab_android__execute_android_scenario', {
        project_identifier: binding.projectId, scenario_id: binding.scenarioIds[0],
        device_id: binding.deviceIds[0], timeout_seconds: 30,
      }),
      scriptedToolCall('other-scenario', 'mcp__testlab_android__execute_android_scenario', {
        project_identifier: binding.projectId, scenario_id: '73a03f4d-c66d-43eb-8663-31b8fab798d4',
        device_id: binding.deviceIds[0], timeout_seconds: 30,
      }),
      scriptedText('The selected parent-run completed.'),
    ]))
    handle.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Execute only the selected saved scenario.' }], source: { kind: 'user' } }))
    // The real parent-run includes runner startup, report publication and DB
    // settlement. Do not confuse this business latency with a Guard failure.
    for (let attempt = 0; attempt < 4500; attempt++) {
      if (handle.agent.session.snapshotEvents().some((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'other-scenario')) break
      await new Promise(resolve => setTimeout(resolve, 10))
      if (attempt === 4499) throw new Error('Android parent-run did not settle within 45 seconds')
    }
    await handle.agent.whenIdle()
    const events = handle.agent.session.snapshotEvents()
    const result = events.find((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'scenario')
    const denied = events.find((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'other-scenario')
    assert.equal(result.data.message.isError, false, JSON.stringify(result.data.message))
    assert.equal(denied.data.message.isError, true)
    const projection = ctx.sessionProjections.stateOf(handle.agent.session, 'android-scenario-runs')
    assert.equal(projection.runs.length, 1)
    assert.equal(projection.runs[0].outcome, 'completed')
    assert.equal(projection.runs[0].passedTests, 1)
    assert.equal(projection.runs[0].failedTests, 0)
    await writeFile(process.env.TESTLAB_ANDROID_SCENARIO_EVIDENCE!, JSON.stringify({
      model: 'scripted-adapter', businessTool: 'mcp__testlab_android__execute_android_scenario',
      guardRejected: true, run: projection.runs[0],
    }, null, 2))
    await handle.dispose()
  } finally {
    if (handle) await writeFile(process.env.TESTLAB_ANDROID_SCENARIO_EVIDENCE!.replace(/\.json$/, '.session.json'), JSON.stringify(handle.agent.session.snapshotEvents(), null, 2))
    await handle?.dispose()
    await ctx.fiber.dispose()
  }
})

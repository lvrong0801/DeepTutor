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
const plugin = await import(process.env.TESTLAB_ANDROID_BINDING_ENTRY ?? new URL('../src/index.ts', import.meta.url).href)

test('real MCP Android Vitest result is projected and an escaping script is rejected', {
  timeout: 45_000,
  skip: !process.env.TESTLAB_ANDROID_SCRIPT_CONFIG || !process.env.TESTLAB_ANDROID_MCP_URL
    || !process.env.TESTLAB_ANDROID_SCRIPT_PATH || !process.env.TESTLAB_ANDROID_EVIDENCE,
}, async () => {
  const binding = JSON.parse(await readFile(process.env.TESTLAB_ANDROID_SCRIPT_CONFIG!, 'utf8'))
  const localScriptPath = process.env.TESTLAB_ANDROID_SCRIPT_PATH!
  const ctx = new Context()
  let handle: any
  try {
    await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
    await ctx.plugin(plugin, { configFile: process.env.TESTLAB_ANDROID_SCRIPT_CONFIG })
    await ctx.plugin(mcpClient, {
      transport: 'streamable-http', serverName: 'testlab_android', url: process.env.TESTLAB_ANDROID_MCP_URL,
      enabledTools: ['execute_android_script'], toolCallTimeoutMs: 35_000,
      failOnStartupError: true, reconnect: { enabled: false },
    })
    await mountAgentLoopTestHarness(ctx)
    handle = await ctx.agents.create({
      sessionId: SessionId(binding.sessionId), agentOptions: { provider: 'test-only', model: 'test-model' },
    })
    const adapter = new LocalAdapter([
      scriptedToolCall('real-script', 'mcp__testlab_android__execute_android_script', {
        local_script_path: localScriptPath, project_identifier: binding.projectId,
        device_id: 'emulator-5554', reporter: 'default', timeout_seconds: 30,
      }),
      scriptedToolCall('escaping-script', 'mcp__testlab_android__execute_android_script', {
        local_script_path: '../escape.spec.ts', project_identifier: binding.projectId,
        device_id: 'emulator-5554', reporter: 'default', timeout_seconds: 30,
      }),
      scriptedText('Authorized real runner completed; escape rejected.'),
    ])
    ctx.llm.registerAdapter(['test-only'], adapter)
    handle.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Run the authorized fixture.' }], source: { kind: 'user' } }))
    await until(() => handle.agent.session.snapshotEvents().some((event: any) => event.type === 'tool/result'
      && event.data.message.toolCallId === 'escaping-script'))
    await handle.agent.whenIdle()
    const events = handle.agent.session.snapshotEvents()
    const success = events.find((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'real-script')
    const denied = events.find((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'escaping-script')
    assert.equal(success.data.message.isError, false, JSON.stringify(success.data.message))
    assert.equal(denied.data.message.isError, true)
    const envelope = JSON.parse(success.data.message.content[0].text)
    const actual = typeof envelope.result === 'string' ? JSON.parse(envelope.result) : envelope.result
    assert.equal(actual.success, true, JSON.stringify(actual))
    assert.equal(actual.return_code, 0)
    const projection = ctx.sessionProjections.stateOf(handle.agent.session, 'android-script-executions')
    assert.equal(projection.runs.length, 1)
    assert.equal(projection.runs[0].outcome, 'completed')
    assert.equal(projection.runs[0].deviceId, 'emulator-5554')
    assert.equal(projection.runs[0].scriptName, 'smoke.spec.ts')
    assert.equal(projection.runs[0].reportAttached, false)
    await writeFile(process.env.TESTLAB_ANDROID_EVIDENCE!, JSON.stringify({
      outcome: projection.runs[0].outcome, returnCode: actual.return_code,
      deviceId: projection.runs[0].deviceId, runner: 'actual-vitest', model: 'scripted-adapter',
      guardRejected: true, businessTool: 'mcp__testlab_android__execute_android_script',
    }, null, 2))
    await handle.dispose()
    assert.equal(handle.agent.ctx.tools.get('testlab_android_list_devices', handle.agent), undefined)
  } finally {
    if (handle) await writeFile(process.env.TESTLAB_ANDROID_EVIDENCE!.replace(/\.json$/, '.session.json'), JSON.stringify(handle.agent.session.snapshotEvents(), null, 2))
    await handle?.dispose()
    await ctx.fiber.dispose()
  }
})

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
const plugin = await import(process.env.TESTLAB_SCHEDULER_BINDING_ENTRY ?? new URL('../src/index.ts', import.meta.url).href)

test('original run_task_now claims a ScheduledTaskRun and rejects another task', {
  timeout: 45_000,
  skip: !process.env.TESTLAB_SCHEDULER_CONFIG || !process.env.TESTLAB_SCHEDULER_MCP_URL || !process.env.TESTLAB_SCHEDULER_EVIDENCE,
}, async () => {
  const binding = JSON.parse(await readFile(process.env.TESTLAB_SCHEDULER_CONFIG!, 'utf8'))
  const forbiddenTaskId = process.env.TESTLAB_SCHEDULER_OTHER_TASK_ID!
  const ctx = new Context()
  let handle: any
  try {
    await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
    await ctx.plugin(plugin, { configFile: process.env.TESTLAB_SCHEDULER_CONFIG })
    await ctx.plugin(mcpClient, {
      transport: 'streamable-http', serverName: 'testlab_scheduler', url: process.env.TESTLAB_SCHEDULER_MCP_URL,
      enabledTools: ['run_task_now'], toolCallTimeoutMs: 15_000,
      failOnStartupError: true, reconnect: { enabled: false },
    })
    await mountAgentLoopTestHarness(ctx)
    handle = await ctx.agents.create({ sessionId: SessionId(binding.sessionId), agentOptions: { provider: 'test-only', model: 'test-model' } })
    ctx.llm.registerAdapter(['test-only'], new LocalAdapter([
      toolCall('allowed', { project_identifier: binding.projectId, task_id: binding.taskId }),
      toolCall('forbidden', { project_identifier: binding.projectId, task_id: forbiddenTaskId }),
      text('The authorized schedule was triggered.'),
    ]))
    handle.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Run only the selected task now.' }], source: { kind: 'user' } }))
    await until(() => handle.agent.session.snapshotEvents().some((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'forbidden'))
    await handle.agent.whenIdle()
    const events = handle.agent.session.snapshotEvents()
    const result = events.find((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'allowed')
    const denied = events.find((event: any) => event.type === 'tool/result' && event.data.message.toolCallId === 'forbidden')
    assert.equal(result.data.message.isError, false, JSON.stringify(result.data.message))
    assert.equal(denied.data.message.isError, true)
    const outer = JSON.parse(result.data.message.content[0].text)
    const actual = typeof outer.result === 'string' ? JSON.parse(outer.result) : outer.result ?? outer
    assert.equal(actual.success, true, JSON.stringify(actual))
    assert.match(actual.message, /第 1 轮/)
    const projection = ctx.sessionProjections.stateOf(handle.agent.session, 'scheduler-runs')
    assert.equal(projection.triggers.length, 1)
    assert.equal(projection.triggers[0].outcome, 'triggered')
    assert.equal(projection.triggers[0].roundNo, 1)
    assert.equal(projection.triggers[0].scheduleRunId, actual.schedule_run_id)
    assert.equal(projection.triggers[0].recordType, 'ScheduledTaskRun')
    await writeFile(process.env.TESTLAB_SCHEDULER_EVIDENCE!, JSON.stringify({
      outcome: 'triggered', roundNo: 1, scheduleRunId: actual.schedule_run_id,
      recordType: 'ScheduledTaskRun', guardRejected: true, model: 'scripted-adapter',
      businessTool: 'mcp__testlab_scheduler__run_task_now', triggerMessage: actual.message,
    }, null, 2))
    await handle.dispose()
  } finally {
    await handle?.dispose()
    await ctx.fiber.dispose()
  }
})

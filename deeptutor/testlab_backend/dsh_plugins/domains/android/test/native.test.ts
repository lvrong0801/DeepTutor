import test from 'node:test'
import assert from 'node:assert/strict'
import { constants } from 'node:fs'
import { copyFile, mkdir, readFile, writeFile } from 'node:fs/promises'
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
const plugin = await import(process.env.TESTLAB_ANDROID_BINDING_ENTRY ?? new URL('../src/index.ts', import.meta.url).href)

test('authorized adb lookup emits a real rooted result and projection', { timeout: 20_000 }, async () => {
  const root = join(ROOT, 'data/tmp/android-domain-tests', `run-${crypto.randomUUID()}`)
  const binaryRoot = join(root, 'sdk tools-with spaces')
  const executable = join(binaryRoot, process.platform === 'win32' ? 'adb.exe' : 'adb')
  await mkdir(binaryRoot, { recursive: true })
  if (process.platform === 'win32') {
    // Exercise a genuine executable process, with no command-shell wrapper.
    await copyFile(process.execPath, executable)
    await writeFile(join(binaryRoot, 'devices'),
      'console.log("List of devices attached")\nconsole.log("mock-emulator device model:TestModel device:virtual transport:local")\n')
  } else {
    await writeFile(executable, '#!/bin/sh\nprintf "List of devices attached\\nmock-emulator device model:TestModel device:virtual transport:local\\n"\n', { mode: 0o700 })
  }
  const configFile = join(root, 'binding.json')
  await writeFile(configFile, JSON.stringify({
    protocol: 'testlab.android.runtime.v1', runId: 'android-loop', projectId: 'local-project', userId: 'local-user',
    sessionId: 'session-android-live', executable, deviceIds: ['mock-emulator'],
    auditFile: join(root, 'audit.jsonl'), timeoutMs: 3000, outputMaxBytes: 4096, maxConcurrent: 1,
  }))
  const ctx = new Context()
  let handle: any
  try {
    await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
    await ctx.plugin(plugin, { configFile })
    await mountAgentLoopTestHarness(ctx)
    handle = await ctx.agents.create({
      sessionId: SessionId('session-android-live'), agentOptions: { provider: 'test-only', model: 'test-model' },
    })
    const other = await ctx.agentLoop.create(SessionId('other-android-session'), { provider: 'test-only', model: 'test-model' })
    assert.equal(other.ctx.tools.get('testlab_android_list_devices'), undefined)
    const adapter = new LocalAdapter([
      scriptedToolCall('android-list', 'testlab_android_list_devices', { device_id: 'mock-emulator' }),
      scriptedText('Device catalog complete.'),
    ])
    ctx.llm.registerAdapter(['test-only'], adapter)
    handle.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'List my authorized device.' }], source: { kind: 'user' } }))
    await until(() => handle.agent.session.snapshotEvents().some((event: any) => event.type === 'tool/result' && event.data.meta !== undefined))
    await handle.agent.whenIdle()
    const result = handle.agent.session.snapshotEvents().find((event: any) => event.type === 'tool/result' && event.data.meta !== undefined)
    assert.equal(result.data.message.isError, false)
    assert.equal(result.data.meta.devices[0].id, 'mock-emulator')
    assert.equal(ctx.sessionProjections.stateOf(handle.agent.session, 'android-devices').catalogs, 1)
    const audit = await readFile(join(root, `${(await import('node:crypto')).createHash('sha256').update(JSON.stringify('android-list')).digest('hex')}.jsonl`), 'utf8')
    assert.match(audit, /"sourceOfTruth":"adb"/)
    await handle.dispose()
    assert.equal(handle.agent.ctx.tools.get('testlab_android_list_devices', handle.agent), undefined)
  } finally {
    await handle?.dispose()
    await ctx.fiber.dispose()
  }
})

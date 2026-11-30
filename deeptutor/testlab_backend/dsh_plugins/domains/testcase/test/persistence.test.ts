import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { mkdtemp, readdir, stat } from 'node:fs/promises'
import { join } from 'node:path'
import { tmpdir } from 'node:os'
import { Context } from '@deepseek-ai/cordis'
import { createUserMessage } from '@deepseek-ai/dsh-llm'
import { SessionId, SessionSeq } from '@deepseek-ai/dsh-session'
import * as JsonlPersistence from '@deepseek-ai/dsh-session-persistence-jsonl'
import SkillRegistry from '@deepseek-ai/dsh-skill'
import { mountAgentLoopTestDependencies, mountAgentLoopTestHarness } from '@deepseek-ai/dsh-agent-loop-testkit'
import type { ProjectionCheckpoint } from '@deepseek-ai/dsh-session-projection'
import * as testcase from '../src/index.ts'
import { readTestcaseSession } from '../src/index.ts'
import { testConfig } from './config.ts'
import { BINDING, makeCase, createArguments, ScriptedAdapter, scriptedText, scriptedToolCall, until } from './fixtures.ts'

async function persistFiles(root: string): Promise<string[]> {
  const entries = await readdir(root, { recursive: true })
  const files: string[] = []
  for (const entry of entries) {
    const path = join(root, entry)
    if ((await stat(path)).isFile()) files.push(path)
  }
  return files
}

describe('JSONL persistence and official Projection restore', () => {
  it('flushes real AgentLoop events and restores their complete records from checkpoint plus tail', async () => {
    const root = await mkdtemp(join(tmpdir(), 'testlab-testcase-jsonl-'))
    const ctx = new Context()
    let handle: Awaited<ReturnType<Context['agents']['create']>> | undefined
    let checkpoint: ProjectionCheckpoint = {}
    try {
      await ctx.plugin(JsonlPersistence, { root })
      await mountAgentLoopTestDependencies(ctx, { systemPrompt: { personaPrefix: '' } })
      await ctx.plugin(SkillRegistry)
      await ctx.plugin(testcase, testConfig(BINDING, async (_input, init) => {
        const body = JSON.parse(String(init?.body)) as { requestId: string; toolCallId: string }
        const testCase = makeCase({
          id: body.toolCallId === 'call-persistence-1' ? 'case-persistence-1' : 'case-persistence-2',
          identifier: body.toolCallId === 'call-persistence-1' ? 'TC-PERSISTENCE-1' : 'TC-PERSISTENCE-2',
        })
        return new Response(JSON.stringify({ protocol: 'testlab.provider.v1', requestId: body.requestId, outcome: 'committed', testCase }), { headers: { 'Content-Type': 'application/json' } })
      }))
      await mountAgentLoopTestHarness(ctx)
      const adapter = new ScriptedAdapter([
        scriptedToolCall('call-persistence-1', 'testcase_case_create', createArguments()),
        scriptedText('Saved the explicitly requested case.'),
        scriptedToolCall('call-persistence-2', 'testcase_case_create', createArguments()),
        scriptedText('Saved the second explicitly requested case.'),
      ])
      ctx.llm.registerAdapter(['test-only'], adapter)
      handle = await ctx.agents.create({ sessionId: SessionId(BINDING.sessionId), agentOptions: { provider: 'test-only', model: 'test-model' } })
      const session = handle.agent.session
      // AgentLoop owns the sole write handle; JSONL routes this real event
      // stream to it. Never create a second writer or invent an onCommit hook.
      handle.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Save this explicitly specified case.' }], source: { kind: 'user' } }))
      await until(() => session.snapshotEvents().some(event => event.type === 'tool/result'))
      await handle.agent.whenIdle()
      const persistedEvent = session.snapshotEvents().find(event => event.type === 'tool/result')
      assert.equal(persistedEvent?.type, 'tool/result')
      assert.equal(persistedEvent.data.message.isError, false, JSON.stringify(persistedEvent.data.message.content))
      assert.notEqual(persistedEvent.data.meta, undefined)
      assert.equal(persistedEvent.data.message.toolCallId, 'call-persistence-1')
      assert.equal(await ctx.sessions.flush(session), true)
      await ctx.sessionPersistence.flush()
      const persistedFirst = await readTestcaseSession(ctx, BINDING)
      assert.equal(persistedFirst.counts.saves, 1)
      assert.notEqual(ctx.sessionPersistence, undefined)
      const firstHandle = await ctx.sessionPersistence.open(session.id, 'read')
      const firstRestore = await testcase.restoreTestcaseProjection(ctx, firstHandle, BINDING)
      checkpoint = firstRestore.checkpoint
      assert.deepEqual(firstRestore.state.records.map(record => record.toolCallId), ['call-persistence-1'])
      assert.equal(firstRestore.replay.floor, 0)
      assert.equal(firstRestore.replay.events[0]?.seq, 0)
      assert.ok(firstRestore.snapshot.asOfSeq >= 0)
      assert.ok((await persistFiles(root)).some(path => path.endsWith('.jsonl') || path.endsWith('.zstd')))
      const fullEventCount = (await firstHandle.read(0)).events.length
      await firstHandle.close()

      handle.agent.followup(createUserMessage({ content: [{ type: 'text', text: 'Save the second explicitly specified case.' }], source: { kind: 'user' } }))
      await handle.agent.whenIdle()
      const secondToolResult = session.snapshotEvents().filter(event => event.type === 'tool/result')[1]
      assert.equal(secondToolResult?.type, 'tool/result')
      assert.equal(secondToolResult.data.message.isError, false, JSON.stringify(secondToolResult.data.message.content))
      assert.equal(secondToolResult.data.message.toolCallId, 'call-persistence-2')
      assert.notEqual(secondToolResult.data.meta, undefined)
      assert.equal(await ctx.sessions.flush(session), true)
      await ctx.sessionPersistence.flush()
      const secondHandle = await ctx.sessionPersistence.open(session.id, 'read')
      const secondRestore = await testcase.restoreTestcaseProjection(ctx, secondHandle, BINDING, checkpoint)
      assert.equal(secondRestore.state.counts.saves, 2)
      assert.deepEqual(secondRestore.state.records.map(record => record.toolCallId), [
        'call-persistence-1', 'call-persistence-2',
      ])
      assert.deepEqual(secondRestore.state.records.map(record => record.testCase.id), [
        'case-persistence-1', 'case-persistence-2',
      ])
      assert.ok(firstRestore.checkpoint.testcase !== undefined)
      assert.ok(secondRestore.checkpoint.testcase !== undefined)
      assert.ok(secondRestore.checkpoint.testcase.seq > firstRestore.checkpoint.testcase.seq)
      const floor = secondRestore.replay.floor
      assert.ok(floor > 0, 'checkpoint must exclude the first persisted prefix')
      assert.equal(floor, firstRestore.checkpoint.testcase.seq)
      const secondEventCount = (await secondHandle.read(0)).events.length
      assert.ok(secondEventCount > fullEventCount)
      assert.ok(secondRestore.replay.events.length < secondEventCount,
        'tail restore must not replay the whole persisted log')
      assert.equal(secondRestore.replay.events[0]?.seq, floor)
      const tailToolResults = secondRestore.replay.events.filter(event => event.type === 'tool/result')
      assert.equal(tailToolResults.length, 1)
      assert.equal(tailToolResults[0]?.seq, secondToolResult.seq)
      assert.ok(secondToolResult.seq > firstRestore.checkpoint.testcase.seq)
      assert.ok(secondRestore.checkpoint.testcase.seq >= secondToolResult.seq)
      assert.equal(tailToolResults[0]?.data.message.toolCallId, 'call-persistence-2')
      const incompatible = structuredClone(checkpoint)
      incompatible.testcase!.ver += 1
      await assert.rejects(
        testcase.restoreTestcaseProjection(ctx, secondHandle, BINDING, {
          testcase: { ...checkpoint.testcase!, seq: SessionSeq(secondEventCount) },
        }),
        /beyond the supplied log end.*re-read from seq 0/,
      )
      // Exactly-log-end is a valid no-op tail, not a shortened log.
      const stale = await testcase.restoreTestcaseProjection(ctx, secondHandle, BINDING, incompatible)
      assert.deepEqual(stale.checkpoint, secondRestore.checkpoint)
      assert.equal(stale.replay.floor, 0)
      assert.equal(stale.replay.events.length, secondEventCount)
      const emptyPrefix = { read: async () => ({ eventState: 'detached' as const, events: [] }) }
      await assert.rejects(
        testcase.restoreTestcaseProjection(ctx, { ...secondHandle, read: emptyPrefix.read }, BINDING, checkpoint),
        /beyond the supplied log end.*re-read from seq 0/,
      )
      await assert.rejects(
        testcase.restoreTestcaseProjection(ctx, {
          ...secondHandle,
          read: async (offset = 0) => ({ eventState: 'detached' as const,
            events: (await secondHandle.read(offset)).events.slice(1) }),
        }, BINDING, checkpoint),
        /invalid starting offset/,
      )
      const fullTail = await secondHandle.read(floor)
      const pageSize = Math.max(1, Math.floor(fullTail.events.length / 2))
      assert.ok((await secondHandle.read(floor, 1)).events.length <= 1)
      assert.equal((await secondHandle.read(floor, 0)).events.length, 0)
      const paged = [
        ...(await secondHandle.read(floor, pageSize)).events,
        ...(await secondHandle.read(floor + pageSize)).events,
      ]
      assert.deepEqual(paged.map(event => event.seq), fullTail.events.map(event => event.seq))
      await assert.rejects(secondHandle.read(floor + 0.5), /non-negative safe integer/)
      await assert.rejects(secondHandle.read(floor, -1), /non-negative safe integer/)
      assert.notEqual(ctx.sessionPersistence, undefined)
      assert.equal(handle.agent.session.id, BINDING.sessionId)
      console.log('checkpoint + tail evidence', {
        checkpointSeq: firstRestore.checkpoint.testcase.seq,
        floor,
        tailEvents: secondRestore.replay.events.length,
        storedEvents: secondEventCount,
        savedToolCallIds: secondRestore.state.records.map(record => record.toolCallId),
        nextCheckpointSeq: secondRestore.checkpoint.testcase.seq,
      })
      await secondHandle.close()
      await assert.rejects(secondHandle.read(0), /closed handle/)
    } finally {
      await handle?.dispose()
      await ctx.fiber.dispose()
      await import('node:fs/promises').then(({ rm }) => rm(root, { recursive: true, force: true }))
    }
  })
})

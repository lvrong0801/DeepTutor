import { createHash } from 'node:crypto'
import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import {
  createDomainEnvelope, DOMAIN_ID, DOMAIN_PROTOCOL, PLUGIN_ID, TESTCASE_SCHEMA,
  type TestcaseOperationMeta, type TestCaseDto,
} from '../src/contracts.ts'
import { foldTestcaseEvent, projectPersistedEvents } from '../src/projection.ts'
import { emptyTestcaseState } from '../src/projection.ts'
import { readPersistedBridgeTail, SerialBridgeQueue } from '../src/bridge.ts'
import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { createRequire } from 'node:module'
import { pathToFileURL } from 'node:url'

const execute = promisify(execFile)
async function until(predicate: () => boolean): Promise<void> {
  for (let count = 0; count < 100; count += 1) {
    if (predicate()) return
    await new Promise(resolve => setTimeout(resolve, 1))
  }
  throw new Error('Expected stable queue acknowledgement')
}

/** Deliberately no Cordis, Agent, Session, SessionHandle or DSH testkit. */
function observation(seq: number): TestcaseOperationMeta {
  assert.equal(seq, 1)
  const testCase: TestCaseDto = {
    id: 'case-stable', identifier: 'TC-STABLE', project_id: 'project-stable', folder_id: null,
    name: 'A stable domain case', description: null, preconditions: null,
    priority: 'medium', state: 'new', test_case_type: 'functional', template: 'test_case',
    feature: null, scenario: null, background: null, automation_status: 'not_automated',
    custom_fields: null, issues: null, owner_id: null, created_by: 'user-stable',
    last_updated_by: 'user-stable', version: 1,
    created_at: '2026-11-23T00:00:00Z', updated_at: '2026-11-23T00:00:00Z',
    steps: [{ id: 'step-1', step_number: 1, action: 'Open form', expected_result: 'Form opens' }], tags: [],
  }
  return {
    protocol: DOMAIN_PROTOCOL, domain: DOMAIN_ID, plugin: PLUGIN_ID, runId: 'run-stable', schema: TESTCASE_SCHEMA,
    eventType: 'testcase/case.saved', operation: 'testcase.case.create', sessionSeq: -1,
    argument_digest: createHash('sha256').update(JSON.stringify({ name: 'A stable domain case' })).digest('hex'),
    toolCallId: 'stable-call', rootCallId: 'stable-call', correlationId: 'stable-call', recordedAt: '2026-11-23T00:00:00Z',
    data: { testCase }, view: {
      kind: 'testcase-case', eventType: 'testcase/case.saved', operation: 'testcase.case.create',
      testCase, sourceOfTruth: 'postgresql', recorded: 'in_memory_committed',
    },
  }
}

describe('Engine-neutral public domain rules', () => {
  it('loads public contracts without loading an engine runtime', async () => {
    const require = createRequire(import.meta.url)
    for (const subpath of ['contracts', 'projection', 'ports', 'bridge']) {
      const entry = pathToFileURL(require.resolve(`../lib/${subpath}.js`)).href
      const script = `
        await import(${JSON.stringify(entry)})
        const runtime = process.moduleLoadList.find(item => item.includes('@deepseek-ai/cordis') || item.includes('@deepseek-ai/dsh-'))
        if (runtime !== undefined) throw new Error('Stable entry loaded DSH: ' + runtime)
      `
      await execute(process.execPath, ['--input-type=module', '--eval', script])
    }
  })

  it('folds and acknowledges direct domain envelopes without a DSH object', async () => {
    const meta = observation(1)
    const envelope = createDomainEnvelope(meta, 'session-stable', 1)
    const binding = {
      protocol: 'testlab.runtime.v1', domain: 'testcase', runId: 'run-stable',
      sessionId: 'session-stable', projectId: 'project-stable', userId: 'user-stable',
    } as const
    const state = projectPersistedEvents([{ seq: 0 }, { seq: 1, envelope }], binding)
    assert.equal(state.counts.saves, 1)
    assert.equal(state.records[0]?.toolCallId, 'stable-call')
    assert.equal(foldTestcaseEvent(state, { seq: 2 }), state)

    const tail = await readPersistedBridgeTail({ read: async () => ({ events: [{ seq: 0 }, { seq: 1, envelope }] }) })
    assert.equal(tail.nextOffset, 2)
    assert.equal(tail.lastObservedSeq, 1)
    const sent: number[] = []
    const queue = new SerialBridgeQueue({ sessionId: 'session-stable', initialOffset: 1 }, binding, {
      queueLimit: 1, send: async event => { sent.push(event.seq) }, onFailure: () => {},
    })
    queue.observe(envelope)
    await until(() => queue.cursor.ackSeq === 1)
    assert.deepEqual(sent, [1])
    await queue.dispose()
  })
})

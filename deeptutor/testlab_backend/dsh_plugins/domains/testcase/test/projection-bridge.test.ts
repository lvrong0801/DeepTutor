import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { createUserMessage } from '@deepseek-ai/dsh-llm'
import { createDomainEnvelope, TestcaseDomainError, type TestcaseDomainEnvelope } from '../src/contracts.ts'
import { validatePersistedObservation } from '../src/records.ts'
import { emptyTestcaseState, foldTestcaseEvent } from '../src/projection.ts'
import { HttpBridgeTransport, SerialBridgeQueue } from '../src/bridge.ts'
import { BINDING, makeCase, makeSession, operationMeta, toolResultEvent, until } from './fixtures.ts'
import { foldDshTestcaseEvent } from '../src/dsh/projection-registry.ts'
import { committedToolResult as committedDshEvent, committedObservation as committedDshEventObservation } from '../src/dsh/events.ts'
import type { TestcasePersistedEvent } from '../src/ports.ts'

import type { SessionEvent } from '@deepseek-ai/dsh-session'
function observation(event: SessionEvent): TestcaseDomainEnvelope {
  const envelope = committedDshEvent(event, BINDING.sessionId, BINDING.runId)
  if (envelope === undefined) throw new Error('Queue test requires a committed domain envelope')
  return envelope
}
// Native Session fixtures are translated by the DSH boundary before reaching the queue.

function makeQueue(binding = BINDING, options: { queueLimit: number; send: (envelope: TestcaseDomainEnvelope, signal: AbortSignal) => Promise<void>; onFailure: (message: string) => void }) {
  return new SerialBridgeQueue({ sessionId: BINDING.sessionId, initialOffset: 0 }, binding, options)
}

const transportOptions = (fetcher: typeof fetch) => ({
  endpoint: 'http://127.0.0.1:8200', requestTimeoutMs: 1000, authorization: 'Bearer test-only-bridge-grant',
  fetch: fetcher, onFailure: () => {},
})
const ack = (envelope: TestcaseDomainEnvelope, accepted = true, seq = envelope.seq) => new Response(JSON.stringify({
  protocol: 'testlab.domain.v1', accepted, runId: envelope.runId, sessionId: envelope.sessionId, seq,
}), { headers: { 'Content-Type': 'application/json' } })

describe('Projection attribution', () => {
  it('preserves reference identity for foreign metadata but rejects corrupted domain events', () => {
    const session = makeSession()
    const initial = emptyTestcaseState()
    session.append('user/message', createUserMessage({ content: [{ type: 'text', text: 'ordinary event' }], source: { kind: 'user' } }), { surfaceOp: 'append' })
    const ordinary = session.snapshotEvents().at(-1)!
    assert.equal(foldTestcaseEvent(initial, { seq: ordinary.seq, envelope: committedDshEvent(ordinary, BINDING.sessionId, BINDING.runId) }, BINDING), initial)
    assert.throws(() => foldDshTestcaseEvent(initial, toolResultEvent(session, operationMeta('c1', makeCase({ project_id: 'other' }))), BINDING), TestcaseDomainError)
    assert.throws(() => foldDshTestcaseEvent(initial, toolResultEvent(session, operationMeta('c1'), { toolCallId: 'different' }), BINDING), TestcaseDomainError)
    assert.throws(() => foldDshTestcaseEvent(initial, toolResultEvent(session, operationMeta('c1'), { runId: 'foreign-run' }), BINDING), TestcaseDomainError)
    const valid = toolResultEvent(session, operationMeta('c1'))
    const projected = foldDshTestcaseEvent(initial, valid, BINDING)
    assert.equal(projected.counts.saves, 1)
    assert.equal(projected.latestSaved?.id, 'case-1')
    assert.equal(committedDshEvent(valid, BINDING.sessionId, BINDING.runId)?.seq, valid.seq)
    const observation: TestcasePersistedEvent = { seq: valid.seq, envelope: committedDshEvent(valid, BINDING.sessionId, BINDING.runId) }
    assert.equal(foldTestcaseEvent(initial, observation, BINDING).counts.saves, 1)
    assert.throws(() => validatePersistedObservation(observation, { ...BINDING, sessionId: 'another-session' }), /Session/)
    const local = committedDshEventObservation(valid, { runId: BINDING.runId }).envelope
    assert.ok(local !== undefined)
    assert.equal(local.runId, BINDING.runId)
    assert.equal('sessionId' in local, false, 'native Session records do not fabricate Session IDs')
    session.append('user/message', createUserMessage({ content: [{ type: 'text', text: 'still ordinary' }], source: { kind: 'user' } }), { surfaceOp: 'append' })
    const second = toolResultEvent(session, operationMeta('c2', makeCase({ version: 2 })))
    const next = foldDshTestcaseEvent(projected, second, BINDING)
    assert.deepEqual(next.records.map(record => record.seq), [valid.seq, second.seq])
    assert.ok(second.seq > valid.seq + 1)
  })
})

describe('SerialBridgeQueue', () => {
  it('keeps non-contiguous domain seqs in order and does not treat in-flight work as acked', async () => {
    const session = makeSession()
    // Stable queue tests do not manufacture Agent or Cordis Context instances.
    const sent: number[] = []
    let release = (): void => {}
    let gate = Promise.resolve()
    const failures: string[] = []
    const queue = makeQueue(BINDING, {
      queueLimit: 4, onFailure: message => failures.push(message),
      send: async envelope => { sent.push(envelope.seq); await gate },
    })
    gate = new Promise<void>(resolve => { release = resolve })
    const first = toolResultEvent(session, operationMeta('c1'))
    queue.observe(observation(first))
    session.append('user/message', createUserMessage({ content: [{ type: 'text', text: 'other event' }], source: { kind: 'user' } }), { surfaceOp: 'append' })
    const second = toolResultEvent(session, operationMeta('c2', makeCase({ version: 2 })))
    queue.observe(observation(second))
    queue.observe(observation(first))
    queue.observe(observation(first))
    await until(() => sent.length === 1)
    assert.equal(queue.cursor.ackSeq, -1)
    assert.equal(queue.cursor.buffered, 2)
    assert.deepEqual([first.seq + 1, second.seq], [second.seq - 1, second.seq])
    release()
    await until(() => queue.cursor.ackSeq === second.seq)
    assert.deepEqual(sent, [first.seq, second.seq])
    assert.deepEqual(failures, [])
    const cursor = await queue.dispose()
    assert.equal(cursor.state, 'stopped')
  })

  it('retains an unacknowledged envelope at the head and requires reconciliation', async () => {
    const session = makeSession()
    // Engine subscription is covered separately by the real AgentLoop tests.
    const failures: string[] = []
    const queue = makeQueue(BINDING, {
      queueLimit: 1, onFailure: message => failures.push(message), send: async () => { throw new Error('not acknowledged') },
    })
    const event = toolResultEvent(session, operationMeta('c1'))
    queue.observe(observation(event))
    await until(() => queue.cursor.state === 'reconciliation_required')
    assert.equal(queue.cursor.ackSeq, -1)
    assert.equal(queue.cursor.buffered, 1)
    assert.match(failures.join(' '), /unacknowledged/)
    const cursor = await queue.dispose()
    assert.equal(cursor.buffered, 1)
  })

  it('rejects invalid domain records and preserves envelopes after overflow', async () => {
    const session = makeSession()
    const sent: number[] = []
    // Engine subscription is covered separately by the real AgentLoop tests.
    const queue = makeQueue(BINDING, {
      queueLimit: 1, onFailure: () => {}, send: async envelope => { sent.push(envelope.seq) },
    })
    assert.throws(() => observation(toolResultEvent(session, operationMeta('cross-run'), { runId: 'foreign-run' })), TestcaseDomainError)
    queue.observe(new Error('Testcase bridge rejected invalid domain metadata; Host reconciliation is required'))
    assert.equal(queue.cursor.state, 'reconciliation_required')
    assert.equal(queue.cursor.buffered, 0)
    assert.equal(queue.cursor.ackSeq, -1)
    await queue.dispose()

    const liveSession = makeSession()
    // Queue overflow is independent of the transport engine.
    let release = (): void => {}
    const gate = new Promise<void>(resolve => { release = resolve })
    const live = makeQueue(BINDING, {
      queueLimit: 1, onFailure: () => {}, send: async envelope => { sent.push(envelope.seq); await gate },
    })
    live.observe(observation(toolResultEvent(liveSession, operationMeta('valid'))))
    await until(() => sent.length === 1)
    assert.equal(live.cursor.ackSeq, -1)
    live.observe(observation(toolResultEvent(liveSession, operationMeta('overflow'))))
    assert.equal(live.cursor.state, 'reconciliation_required')
    assert.equal(live.cursor.buffered, 1)
    assert.equal(live.cursor.ackSeq, -1)
    assert.equal(sent.length, 1)
    release()
    await live.dispose(60_000)
  })

  it('acks the in-flight envelope during a bounded graceful shutdown', async () => {
    const session = makeSession()
    let release = (): void => {}
    const gate = new Promise<void>(resolve => { release = resolve })
    const queue = makeQueue(BINDING, {
      queueLimit: 1, onFailure: () => {}, send: async () => { await gate },
    })
    const envelope = observation(toolResultEvent(session, operationMeta('drain')))
    queue.observe(envelope)
    await until(() => queue.cursor.latestObservedSeq === envelope.seq)
    let disposeFinished = false
    const disposed = queue.dispose(1000).then(cursor => { disposeFinished = true; return cursor })
    await new Promise(resolve => setTimeout(resolve, 5))
    assert.equal(disposeFinished, false)
    release()
    assert.equal((await disposed).ackSeq, envelope.seq)
    assert.equal(queue.cursor.buffered, 0)
  })

  it('replays only events from its initial Session offset, without interpreting history as Host acks', async () => {
    const sent: number[] = []
    const queue = new SerialBridgeQueue({ sessionId: BINDING.sessionId, initialOffset: 1 }, BINDING,
      { queueLimit: 2, onFailure: () => {}, send: async envelope => { sent.push(envelope.seq) } })
    queue.observe(createDomainEnvelope(operationMeta('old'), BINDING.sessionId, 0))
    assert.equal(queue.cursor.ackSeq, -1)
    assert.equal(queue.cursor.latestObservedSeq, -1)
    queue.observe(createDomainEnvelope(operationMeta('new'), BINDING.sessionId, 1))
    assert.equal(queue.cursor.latestObservedSeq, 1)
    await until(() => queue.cursor.ackSeq === 1)
    assert.deepEqual(sent, [1])
    queue.observe(new Error('stop before ack'))
    assert.equal(queue.cursor.ackSeq, 1)
    await queue.dispose()
  })

  it('does not advance cursors for late success or failure after disposal', { timeout: 3000 }, async () => {
    const session = makeSession()
    let succeed = (): void => {}
    let fail = (): void => {}
    let firstSent = false
    let secondSent = false
    const success = new Promise<void>(resolve => { succeed = resolve })
    const failure = new Promise<void>((_resolve, reject) => { fail = () => reject(new Error('late failure')) })
    const first = makeQueue(BINDING, { queueLimit: 1, onFailure: () => {}, send: () => { firstSent = true; return success } })
    const firstEvent = observation(toolResultEvent(session, operationMeta('late-success')))
    first.observe(firstEvent)
    await until(() => firstSent)
    const stopped = await first.dispose(5)
    succeed()
    await new Promise(resolve => setTimeout(resolve, 10))
    assert.deepEqual(first.cursor, stopped)
    assert.equal(first.cursor.ackSeq, -1)
    assert.equal(first.cursor.buffered, 1)

    const second = makeQueue(BINDING, { queueLimit: 1, onFailure: () => {}, send: () => { secondSent = true; return failure } })
    const secondEvent = observation(toolResultEvent(session, operationMeta('late-failure')))
    second.observe(secondEvent)
    await until(() => secondSent)
    const secondStopped = await second.dispose(5)
    fail()
    await new Promise(resolve => setTimeout(resolve, 10))
    assert.deepEqual(second.cursor, secondStopped)
  })

  it('returns from a bounded drain even when a transport ignores cancellation', { timeout: 3000 }, async () => {
    const session = makeSession()
    let sent = false
    const queue = makeQueue(BINDING, {
      queueLimit: 1, onFailure: () => {}, send: () => { sent = true; return new Promise<void>(() => {}) },
    })
    queue.observe(observation(toolResultEvent(session, operationMeta('pending'))))
    await until(() => sent)
    await assert.rejects(queue.dispose(-1), /non-negative integer/)
    const cursor = await queue.dispose(5)
    assert.equal(cursor.state, 'stopped')
    assert.equal(cursor.buffered, 1)
    assert.equal(cursor.ackSeq, -1)
  })
})

describe('HttpBridgeTransport', () => {
  it('accepts only the exact matching acknowledgement', async () => {
    const envelope = committedDshEvent(toolResultEvent(makeSession(), operationMeta('c1')), BINDING.sessionId, BINDING.runId)!
    const client = new HttpBridgeTransport(transportOptions(async () => ack(envelope)))
    await client.deliver(envelope, new AbortController().signal)
    for (const response of [ack(envelope, false), ack(envelope, true, envelope.seq + 1), new Response('not json')]) {
      const failing = new HttpBridgeTransport(transportOptions(async () => response))
      await assert.rejects(failing.deliver(envelope, new AbortController().signal), /not acknowledged/)
    }
  })
})

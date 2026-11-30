import type { Context } from '@deepseek-ai/cordis'
import type { Agent } from '@deepseek-ai/dsh-agent'
import type { SessionRuntimeBinding } from '../contracts.ts'
import type { TestcaseEventSink } from '../ports.ts'
import type { SerialBridgeQueue } from '../bridge.ts'
import { createLiveTestcaseEventStream } from './live-session.ts'

/** Keep Agent listeners out of the queue's stable event/ack algorithm. */
export function createTestcaseEventSource(
  owner: Context,
  agent: Agent,
  binding: SessionRuntimeBinding,
  queue: SerialBridgeQueue,
): () => void {
  const sink: TestcaseEventSink = envelope => { queue.observe(envelope) }
  return createLiveTestcaseEventStream(owner, agent, binding, sink)
}

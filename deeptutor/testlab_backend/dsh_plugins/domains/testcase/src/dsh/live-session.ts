import type { Context } from '@deepseek-ai/cordis'
import type { Agent } from '@deepseek-ai/dsh-agent'
import type { SessionRuntimeBinding, TestcaseDomainEnvelope } from '../contracts.ts'
import { committedToolResult } from './events.ts'

/** Native committed-event subscription; queue ordering is engine-neutral. */
export function createLiveTestcaseEventStream(
  owner: Context,
  agent: Agent,
  binding: SessionRuntimeBinding,
  sink: (envelope: TestcaseDomainEnvelope | Error) => void,
): () => void {
  // The Agent scope controls event visibility; the exact listener disposer
  // belongs to the domain's rollback and domain-only unload boundary.
  return owner.on('session/event', (session, event) => {
    if (session.id !== agent.session.id) return
    try {
      const envelope = committedToolResult(event, binding.sessionId, binding.runId)
      if (envelope !== undefined) sink(envelope)
    } catch {
      sink(new Error('Testcase bridge rejected invalid domain metadata; Host reconciliation is required'))
    }
  })
}

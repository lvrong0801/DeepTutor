import type { Context } from '@deepseek-ai/cordis'
import type { SessionRuntimeBinding } from './contracts.ts'

// The Agent-scoped registry in dsh/runtime.ts associates native tools with
// these immutable Host bindings; this module owns neither Agents nor Fibers.
export class SessionBindingRegistry {
  readonly #bindings = new Map<string, SessionRuntimeBinding>()

  register(binding: SessionRuntimeBinding, protocol: string, signal?: AbortSignal): void {
    if (binding.protocol !== protocol) throw new Error('testcase runtime binding protocol mismatch')
    if (this.#bindings.has(binding.sessionId)) throw new Error(`duplicate testcase binding for session ${binding.sessionId}`)
    if (signal?.aborted) throw new Error('testcase runtime binding creation cancelled')
    if (binding.runId.length === 0 || binding.projectId.length === 0 || binding.userId.length === 0) throw new Error('testcase binding requires run, project and user ownership')
    this.#bindings.set(binding.sessionId, binding)
  }

  get(protocol: string, sessionId: string, callId: string): SessionRuntimeBinding {
    const binding = this.#bindings.get(sessionId)
    if (binding === undefined || binding.protocol !== protocol) throw new Error('[permission_denied] no testcase run binding exists for this Agent Session')
    if (callId.length === 0) throw new Error('tool call identity is required')
    return binding
  }

  clear(): void {
    this.#bindings.clear()
  }

  remove(sessionId: string): void {
    this.#bindings.delete(sessionId)
  }
}

export function warn(ctx: Pick<Context, 'logger'>, message: string): void {
  ctx.logger('testlab-domain-testcase').warn(message)
}

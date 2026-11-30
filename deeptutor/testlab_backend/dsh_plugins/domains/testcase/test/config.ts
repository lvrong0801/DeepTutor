import type { DomainConfig } from '../src/contracts.ts'
import { BINDING } from './fixtures.ts'

/** Shared setup without importing and re-executing an AgentLoop test suite. */
export function testConfig(binding = BINDING, fetcher?: typeof globalThis.fetch): DomainConfig {
  return {
    bindings: [{ metadata: binding, sessionIds: [binding.sessionId] }],
    provider: { id: 'test-only', endpoint: 'http://127.0.0.1:8200', requestTimeoutMs: 1000, reconciliationTimeoutMs: 0 },
    authorize: async () => ({ authorization: 'Bearer test-only-grant-123' }),
    bridge: { endpoint: 'http://127.0.0.1:8200', requestTimeoutMs: 1000, queueLimit: 8 },
    bridgeAuthorization: 'Bearer test-only-bridge-123',
    ...(fetcher === undefined ? {} : { fetch: fetcher }),
  }
}

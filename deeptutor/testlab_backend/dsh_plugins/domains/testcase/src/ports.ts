import type { ExecutionIdentity, SessionRuntimeBinding, TestcaseDomainEnvelope, TestcaseOperation } from './contracts.ts'

// Re-export only stable business contracts from the engine-neutral port entry.
// These are business DTO types only, with no Agent, Session, Cordis
// runtime or DSH module import. Changing DSH must not change this contract.
export type { ExecutionIdentity, SessionRuntimeBinding, TestcaseDomainEnvelope }

/** Stable Provider port: no Cordis Context, Agent, Session or credentials in its contract. */
export interface TestcaseProviderPort {
  execute(
    binding: SessionRuntimeBinding,
    operation: TestcaseOperation,
    args: unknown,
    identity: ExecutionIdentity,
  ): Promise<{ readonly outcome: 'committed'; readonly testCase: import('./contracts.ts').TestCaseDto }>
}

/** The engine supplies committed envelopes; the queue owns ordering and acknowledgement rules. */
export type TestcaseEventSink = (envelope: TestcaseDomainEnvelope | Error) => void

/** Engine-specific persisted tail; consumers do not import DSH SessionEvent or handles. */
export interface TestcasePersistedEvent {
  readonly seq: number
  readonly envelope?: TestcaseDomainEnvelope | undefined
}

export interface TestcaseEventPage {
  readonly events: readonly TestcasePersistedEvent[]
}

export interface TestcaseReplayPort {
  read(offset: number, limit?: number): Promise<TestcaseEventPage>
}

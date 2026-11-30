import { type SessionRuntimeBinding, type TestcaseDomainEnvelope, type TestcaseSessionObservation, type TestcaseProjectionState } from './contracts.ts';
/** An adapter has already validated the native event and its attribution. */
export declare function envelopeFromValidatedMeta(meta: TestcaseDomainEnvelope, binding: Pick<SessionRuntimeBinding, 'runId' | 'sessionId'>): TestcaseDomainEnvelope;
export declare function validatePersistedObservation(event: import('./ports.ts').TestcasePersistedEvent, binding: Pick<SessionRuntimeBinding, 'runId' | 'sessionId'>): TestcaseDomainEnvelope | undefined;
/** Stable pure fold: no DSH event types, Session handles, Cordis effects or tool DSL. */
export declare function foldTestcaseEnvelope(state: TestcaseProjectionState, envelope: TestcaseSessionObservation | TestcaseDomainEnvelope | undefined, binding?: Pick<SessionRuntimeBinding, 'runId' | 'projectId'> | SessionRuntimeBinding): TestcaseProjectionState;
//# sourceMappingURL=records.d.ts.map
import {
  TESTCASE_SCHEMA, TestcaseDomainError, domainEnvelopeWithVersionSchema, sessionObservationSchema,
  type SessionRuntimeBinding, type TestcaseDomainEnvelope, type TestcaseSessionObservation,
  type TestcaseOperationRecord, type TestcaseProjectionState,
} from './contracts.ts'

/** An adapter has already validated the native event and its attribution. */
export function envelopeFromValidatedMeta(meta: TestcaseDomainEnvelope, binding: Pick<SessionRuntimeBinding, 'runId' | 'sessionId'>): TestcaseDomainEnvelope {
  if (meta.runId !== binding.runId || meta.sessionId !== binding.sessionId) {
    throw new TestcaseDomainError('Rejected testcase replay outside the bound run or Session', 'protocol_error')
  }
  return meta
}

export function validatePersistedObservation(
  event: import('./ports.ts').TestcasePersistedEvent,
  binding: Pick<SessionRuntimeBinding, 'runId' | 'sessionId'>,
): TestcaseDomainEnvelope | undefined {
  const { envelope } = event
  if (envelope === undefined || event.seq !== envelope.seq) return undefined
  try {
    return envelopeFromValidatedMeta(domainEnvelopeWithVersionSchema.parse(envelope), binding)
  } catch (error) {
    if (error instanceof TestcaseDomainError) throw error
    throw new TestcaseDomainError('Rejected invalid persisted testcase record', 'protocol_error')
  }
}

/** Stable pure fold: no DSH event types, Session handles, Cordis effects or tool DSL. */
export function foldTestcaseEnvelope(
  state: TestcaseProjectionState,
  envelope: TestcaseSessionObservation | TestcaseDomainEnvelope | undefined,
  binding?: Pick<SessionRuntimeBinding, 'runId' | 'projectId'> | SessionRuntimeBinding,
): TestcaseProjectionState {
  if (envelope === undefined) return state
  if (binding !== undefined) {
    if (envelope.runId !== binding.runId) {
      throw new TestcaseDomainError('Rejected testcase replay outside the bound run', 'protocol_error')
    }
    if ('sessionId' in binding) {
      const scoped = domainEnvelopeWithVersionSchema.safeParse(envelope)
      if (!scoped.success || scoped.data.sessionId !== binding.sessionId) {
        throw new TestcaseDomainError('Rejected testcase replay outside the bound Session', 'protocol_error')
      }
    }
    if (envelope.toolCallId.length === 0 || envelope.rootCallId.length === 0 || envelope.seq < 0) {
      throw new TestcaseDomainError('Rejected invalid testcase record attribution', 'protocol_error')
    }
  }
  const record: TestcaseOperationRecord = {
    seq: envelope.seq,
    eventType: envelope.eventType,
    operation: envelope.operation,
    toolCallId: envelope.toolCallId,
    rootCallId: envelope.rootCallId,
    testCase: envelope.data.testCase,
  }
  if (binding !== undefined && record.testCase.project_id !== binding.projectId) {
    throw new TestcaseDomainError('Rejected testcase replay outside the bound project', 'protocol_error')
  }
  return {
    schema: TESTCASE_SCHEMA,
    latestSaved: record.eventType === 'testcase/case.saved' ? record.testCase : state.latestSaved,
    records: [...state.records, record],
    counts: {
      reads: state.counts.reads + (record.eventType === 'testcase/case.read' ? 1 : 0),
      saves: state.counts.saves + (record.eventType === 'testcase/case.saved' ? 1 : 0),
    },
  }
}

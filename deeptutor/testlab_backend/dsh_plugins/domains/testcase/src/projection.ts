import {
  TESTCASE_SCHEMA, testCaseViewSchema, testcaseStateSchema,
  type SessionRuntimeBinding, type TestcaseProjectionState, type TestcaseSummaryView,
} from './contracts.ts'
import type { TestcasePersistedEvent } from './ports.ts'
import { foldTestcaseEnvelope } from './records.ts'

export const EMPTY_TESTCASE_STATE: TestcaseProjectionState = {
  schema: TESTCASE_SCHEMA,
  latestSaved: null,
  records: [],
  counts: { reads: 0, saves: 0 },
}

export function emptyTestcaseState(): TestcaseProjectionState {
  return structuredClone(EMPTY_TESTCASE_STATE)
}

/** Stable, synchronous fold. A real DSH adapter supplies committed observations. */
export function foldTestcaseEvent(
  state: TestcaseProjectionState,
  event: TestcasePersistedEvent,
  binding?: SessionRuntimeBinding,
): TestcaseProjectionState {
  return foldTestcaseEnvelope(state, event.envelope, binding === undefined ? undefined : { runId: binding.runId, projectId: binding.projectId })
}

/** Serializable definition vocabulary; only DSH registration consumes it as a native definition. */
export const testcaseProjectionDefinition = {
  key: 'testcase' as const,
  stateVersion: 1,
  stateSchema: testcaseStateSchema,
  init: emptyTestcaseState,
  apply: foldTestcaseEvent,
  wire: {
    viewSchema: testCaseViewSchema,
    view: (state: TestcaseProjectionState): TestcaseSummaryView => ({ latestSaved: state.latestSaved, counts: state.counts }),
  },
}

export interface ProjectionCheckpointRow {
  readonly ver: number
  readonly seq: number
  readonly val: unknown
}

/** Same serialized checkpoint/watermark data, without changing provider or Host contracts. */
export type ProjectionCheckpoint = Record<string, ProjectionCheckpointRow>
export interface ProjectionSnapshot {
  readonly asOfSeq: number
  readonly values: { testcase?: TestcaseSummaryView }
}

export function boundTestcaseProjectionDefinition(binding: SessionRuntimeBinding): typeof testcaseProjectionDefinition {
  return {
    ...testcaseProjectionDefinition,
    apply: (state, event) => foldTestcaseEvent(state, event, binding),
  }
}

export function projectPersistedEvents(events: readonly TestcasePersistedEvent[], binding: SessionRuntimeBinding): TestcaseProjectionState {
  let state = emptyTestcaseState()
  for (const event of events) state = foldTestcaseEvent(state, event, binding)
  return state
}

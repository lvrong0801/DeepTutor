import type { Context } from '@deepseek-ai/cordis'
import SessionProjectionRegistry, { type ProjectionCheckpoint, type ProjectionSnapshot } from '@deepseek-ai/dsh-session-projection'
import { SessionLogOffset, type Session, type SessionEvent } from '@deepseek-ai/dsh-session'
import type { SessionHandle } from '@deepseek-ai/dsh-session-persistence'
import {
  TestcaseDomainError, testcaseStateSchema,
  type SessionRuntimeBinding, type TestcaseProjectionState,
} from '../contracts.ts'
import { testcaseProjectionDefinition } from '../projection.ts'
import { foldTestcaseEnvelope } from '../records.ts'
import { committedObservation } from './events.ts'

/** Only this engine adapter interprets DSH's native Session event vocabulary. */
export function foldDshTestcaseEvent(
  state: TestcaseProjectionState,
  event: SessionEvent,
  binding?: SessionRuntimeBinding,
): TestcaseProjectionState {
  // The live Projection scopes by run/project, exactly as its original pure fold.
  const { envelope, error } = committedObservation(event, binding === undefined ? {} : { runId: binding.runId })
  if (error !== undefined) throw error
  if (envelope === undefined) return state
  if (binding !== undefined && envelope.data.testCase.project_id !== binding.projectId) {
    throw new TestcaseDomainError('Rejected testcase replay outside the bound project', 'protocol_error')
  }
  // The registry handle supplies Session ownership; native projection state
  // folds only the validated run/project-filtered record, never a Host ack.
  return foldTestcaseEnvelope(state, envelope,
    binding === undefined ? undefined : { runId: binding.runId, projectId: binding.projectId })
}

function definition(binding?: SessionRuntimeBinding) {
  return { ...testcaseProjectionDefinition, apply: (state: TestcaseProjectionState, event: SessionEvent) => foldDshTestcaseEvent(state, event, binding) }
}

export function registerTestcaseProjection(ctx: Context, binding?: SessionRuntimeBinding): {
  stateOf(session: Session): TestcaseProjectionState | undefined
  dispose(): void
} {
  const dispose = ctx.sessionProjections.register(definition(binding))
  return { stateOf: session => ctx.sessionProjections.stateOf(session, 'testcase'), dispose }
}

export interface RestoredTestcaseProjection {
  state: TestcaseProjectionState
  checkpoint: ProjectionCheckpoint
  snapshot: ProjectionSnapshot
  replay: { floor: ReturnType<typeof SessionLogOffset>; events: readonly SessionEvent[] }
}

/** Exact official SessionHandle + checkpoint + tail semantics from this DSH baseline. */
export async function restoreTestcaseProjection(
  parent: Context,
  handle: Pick<SessionHandle, 'read' | 'header' | 'inheritedEventCount'>,
  binding: SessionRuntimeBinding,
  checkpoint: ProjectionCheckpoint = {},
): Promise<RestoredTestcaseProjection> {
  const ctx = parent.isolate('sessionProjections')
  const fiber = ctx.plugin({ name: 'testlab-testcase-projection-replay', apply() {} })
  try {
    await fiber.ctx.plugin(SessionProjectionRegistry)
    const registry = fiber.ctx.get('sessionProjections', false)
    if (registry === undefined) throw new Error('Isolated Session projection registry is unavailable')
    registry.register(definition(binding))
    const row = checkpoint.testcase
    const replayCheckpoint = row === undefined || row.ver === testcaseProjectionDefinition.stateVersion ? checkpoint : {}
    const floor = registry.restoreFloor(replayCheckpoint) ?? SessionLogOffset(0)
    const events: SessionEvent[] = []
    for (;;) {
      const page = await handle.read(floor + events.length, 1024)
      if (page.events.length === 0) break
      if (Number(page.events[0]?.seq) !== floor + events.length) throw new Error('Session replay tail has an invalid starting offset')
      events.push(...page.events)
      if (page.events.length < 1024) break
    }
    const restored = registry.restore(replayCheckpoint, events, floor, handle.header, handle.inheritedEventCount)
    const restoredRow = restored.checkpoint.testcase
    if (restoredRow === undefined) throw new Error('Session replay produced no testcase projection')
    return {
      state: testcaseStateSchema.parse(restoredRow.val), checkpoint: restored.checkpoint,
      snapshot: restored.snapshot, replay: { floor, events: structuredClone(events) },
    }
  } finally {
    await fiber.dispose()
  }
}

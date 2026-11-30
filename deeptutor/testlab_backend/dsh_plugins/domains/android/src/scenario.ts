import { z } from 'zod'
import type { Context } from '@deepseek-ai/cordis'
import type { SessionEvent } from '@deepseek-ai/dsh-session'
import type { AndroidBinding } from './contracts.ts'

export const SCENARIO_TOOL_NAME = 'mcp__testlab_android__execute_android_scenario'
export const SCENARIO_PROJECTION_KEY = 'android-scenario-runs'
const runSchema = z.strictObject({
  schema: z.literal('android/scenario-run.v1'), runId: z.uuid(), scenarioId: z.uuid(),
  identifier: z.string().min(1).max(128), outcome: z.enum(['completed', 'failed', 'cancelled']),
  totalTests: z.number().int().min(0), passedTests: z.number().int().min(0),
  failedTests: z.number().int().min(0), skippedTests: z.number().int().min(0),
  durationMs: z.number().int().min(0).nullable(), errorMessage: z.string().max(4000).nullable(),
  toolCallId: z.string().min(1).max(256),
})
export type AndroidScenarioRun = z.infer<typeof runSchema>
type State = { runs: AndroidScenarioRun[]; selectedCalls: { toolCallId: string; scenarioId: string }[] }

export function authorizeScenarioArguments(binding: AndroidBinding, value: unknown): boolean {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const args = value as Record<string, unknown>
  return Object.keys(args).every(key => ['project_identifier', 'scenario_id', 'device_id', 'timeout_seconds'].includes(key))
    && args.project_identifier === binding.projectId
    && typeof args.scenario_id === 'string' && binding.scenarioIds.includes(args.scenario_id)
    && (args.device_id === undefined || typeof args.device_id === 'string' && binding.deviceIds.includes(args.device_id))
    && (args.timeout_seconds === undefined || Number.isInteger(args.timeout_seconds)
      && Number(args.timeout_seconds) >= 1 && Number(args.timeout_seconds) <= binding.scriptTimeoutSeconds)
}

export function scenarioMetadataFromToolRun(binding: AndroidBinding, event: SessionEvent, scenarioId: string): AndroidScenarioRun | undefined {
  const detail = event.data as any
  const message = detail?.message
  if (!message || message.isError || detail.error !== undefined) return undefined
  const text = (message.content ?? []).filter((block: any) => block.type === 'text').map((block: any) => block.text ?? '').join('\n')
  if (!text) return undefined
  const outer = JSON.parse(text)
  const data = typeof outer.result === 'string' ? JSON.parse(outer.result) : outer.result ?? outer
  if (typeof data.success !== 'boolean' || typeof data.status !== 'string') throw new Error('original Android parent-run omitted its outcome')
  if (data.status === 'running' || data.status === 'pending') throw new Error('a running Android parent-run cannot be projected as final')
  if (!binding.scenarioIds.includes(scenarioId)) throw new Error('Android scenario projection is outside the binding')
  return runSchema.parse({
    schema: 'android/scenario-run.v1', runId: data.run_id, scenarioId,
    identifier: data.identifier, outcome: data.status === 'completed' && data.failed_tests === 0 ? 'completed' : data.status === 'cancelled' ? 'cancelled' : 'failed',
    totalTests: data.total_tests, passedTests: data.passed_tests, failedTests: data.failed_tests,
    skippedTests: data.skipped_tests, durationMs: data.duration_ms ?? null,
    errorMessage: data.error_message ?? null, toolCallId: message.toolCallId,
  })
}

export function registerAndroidScenarioProjection(ctx: Context, binding: AndroidBinding) {
  const registry = ctx.get('sessionProjections', false)
  if (registry === undefined) throw new Error('Android scenario projection registry is unavailable')
  return registry.register({
    key: SCENARIO_PROJECTION_KEY, stateVersion: 1, init: () => ({ runs: [], selectedCalls: [] }),
    stateSchema: z.object({ runs: z.array(runSchema), selectedCalls: z.array(z.strictObject({ toolCallId: z.string(), scenarioId: z.uuid() })) }),
    apply: (state: State, event: SessionEvent): State => {
      if (event.type === 'tool/call' && event.data.name === SCENARIO_TOOL_NAME) {
        try {
          const args = JSON.parse(event.data.arguments)
          if (!authorizeScenarioArguments(binding, args)) return state
          return { ...state, selectedCalls: [...state.selectedCalls, { toolCallId: event.data.callId, scenarioId: args.scenario_id }] }
        } catch { return state }
      }
      if (event.type !== 'tool/result') return state
      const selected = state.selectedCalls.find(call => call.toolCallId === (event.data as any).message?.toolCallId)
      if (selected === undefined) return state
      const result = scenarioMetadataFromToolRun(binding, event, selected.scenarioId)
      return result === undefined ? state : { ...state, runs: [...state.runs, result] }
    },
    wire: { viewSchema: z.object({ runs: z.array(runSchema) }), view: (state: State) => ({ runs: state.runs }) },
  })
}

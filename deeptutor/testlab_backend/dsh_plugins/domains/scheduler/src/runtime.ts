import { z } from 'zod'
import type { Context } from '@deepseek-ai/cordis'
import type { SessionEvent } from '@deepseek-ai/dsh-session'
import { type SchedulerBinding, type SchedulerTriggerMetadata, triggerMetadataSchema } from './contracts.ts'

export const TASK_TOOL_NAME = 'mcp__testlab_scheduler__run_task_now'
export const SCHEDULER_PROJECTION_KEY = 'scheduler-runs'
type State = { triggers: SchedulerTriggerMetadata[]; selectedCalls: string[] }

export function authorizeTaskArguments(binding: SchedulerBinding, value: unknown): boolean {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const args = value as Record<string, unknown>
  return Object.keys(args).every(key => ['project_identifier', 'task_id'].includes(key))
    && args.project_identifier === binding.projectId && args.task_id === binding.taskId
}

export function metadataFromTaskTrigger(binding: SchedulerBinding, event: SessionEvent): SchedulerTriggerMetadata | undefined {
  const detail = event.data as any
  const message = detail?.message
  if (!message || message.isError || detail.error !== undefined) return undefined
  const text = (message.content ?? []).filter((block: any) => block.type === 'text')
    .map((block: any) => block.text ?? '').join('\n')
  if (!text) return undefined
  const outer = JSON.parse(text)
  const result = typeof outer.result === 'string' ? JSON.parse(outer.result) : outer.result ?? outer
  if (typeof result.success !== 'boolean') throw new Error('scheduler result omitted its success state')
  return triggerMetadataSchema.parse({
    schema: 'scheduler/task-trigger.v1', runId: binding.runId,
    projectId: binding.projectId, userId: binding.userId, taskId: binding.taskId,
    toolCallId: message.toolCallId, outcome: result.success ? 'triggered' : 'rejected',
    recordType: 'ScheduledTaskRun', scheduleRunId: result.schedule_run_id ?? null,
    roundNo: result.success ? Number.parseInt(String(result.message?.match(/第 (\d+) 轮/)?.[1] ?? '1'), 10) : 0,
  })
}

export function registerSchedulerProjection(ctx: Context, binding: SchedulerBinding) {
  const registry = ctx.get('sessionProjections', false)
  if (registry === undefined) throw new Error('scheduler projection registry is unavailable')
  return registry.register({
    key: SCHEDULER_PROJECTION_KEY, stateVersion: 1, init: () => ({ triggers: [], selectedCalls: [] }),
    stateSchema: z.object({ triggers: z.array(triggerMetadataSchema), selectedCalls: z.array(z.string()) }),
    apply: (state: State, event: SessionEvent): State => {
      if (event.type === 'tool/call') {
        if (event.data.name !== TASK_TOOL_NAME) return state
        try {
          if (!authorizeTaskArguments(binding, JSON.parse(event.data.arguments))) return state
          return { ...state, selectedCalls: [...state.selectedCalls, event.data.callId] }
        } catch { return state }
      }
      if (event.type !== 'tool/result' || !state.selectedCalls.includes((event.data as any).message?.toolCallId)) return state
      const result = metadataFromTaskTrigger(binding, event)
      return result === undefined ? state : { ...state, triggers: [...state.triggers, result] }
    },
    wire: { viewSchema: z.object({ triggers: z.array(triggerMetadataSchema) }), view: (state: State) => ({ triggers: state.triggers }) },
  })
}

import { z } from 'zod'

const identifier = z.string().trim().min(1).max(128)
export const runtimeBindingSchema = z.strictObject({
  protocol: z.literal('testlab.scheduler.runtime.v1'), runId: identifier,
  projectId: identifier, userId: identifier, sessionId: identifier,
  taskId: z.uuid(), targetType: z.literal('test_scenarios'),
})
export type SchedulerBinding = z.infer<typeof runtimeBindingSchema>
export const triggerMetadataSchema = z.strictObject({
  schema: z.literal('scheduler/task-trigger.v1'), runId: identifier,
  projectId: identifier, userId: identifier, taskId: z.uuid(), toolCallId: identifier,
  outcome: z.enum(['triggered', 'rejected']), recordType: z.literal('ScheduledTaskRun'),
  scheduleRunId: z.uuid().nullable(), roundNo: z.number().int().min(0),
})
export type SchedulerTriggerMetadata = z.infer<typeof triggerMetadataSchema>
export function parseSchedulerBinding(value: unknown): Readonly<SchedulerBinding> {
  return Object.freeze(runtimeBindingSchema.parse(value))
}

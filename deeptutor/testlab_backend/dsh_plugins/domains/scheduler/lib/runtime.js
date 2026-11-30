import { z } from 'zod';
import { triggerMetadataSchema } from "./contracts.js";
export const TASK_TOOL_NAME = 'mcp__testlab_scheduler__run_task_now';
export const SCHEDULER_PROJECTION_KEY = 'scheduler-runs';
export function authorizeTaskArguments(binding, value) {
    if (!value || typeof value !== 'object' || Array.isArray(value))
        return false;
    const args = value;
    return Object.keys(args).every(key => ['project_identifier', 'task_id'].includes(key))
        && args.project_identifier === binding.projectId && args.task_id === binding.taskId;
}
export function metadataFromTaskTrigger(binding, event) {
    const detail = event.data;
    const message = detail?.message;
    if (!message || message.isError || detail.error !== undefined)
        return undefined;
    const text = (message.content ?? []).filter((block) => block.type === 'text')
        .map((block) => block.text ?? '').join('\n');
    if (!text)
        return undefined;
    const outer = JSON.parse(text);
    const result = typeof outer.result === 'string' ? JSON.parse(outer.result) : outer.result ?? outer;
    if (typeof result.success !== 'boolean')
        throw new Error('scheduler result omitted its success state');
    return triggerMetadataSchema.parse({
        schema: 'scheduler/task-trigger.v1', runId: binding.runId,
        projectId: binding.projectId, userId: binding.userId, taskId: binding.taskId,
        toolCallId: message.toolCallId, outcome: result.success ? 'triggered' : 'rejected',
        recordType: 'ScheduledTaskRun', scheduleRunId: result.schedule_run_id ?? null,
        roundNo: result.success ? Number.parseInt(String(result.message?.match(/第 (\d+) 轮/)?.[1] ?? '1'), 10) : 0,
    });
}
export function registerSchedulerProjection(ctx, binding) {
    const registry = ctx.get('sessionProjections', false);
    if (registry === undefined)
        throw new Error('scheduler projection registry is unavailable');
    return registry.register({
        key: SCHEDULER_PROJECTION_KEY, stateVersion: 1, init: () => ({ triggers: [], selectedCalls: [] }),
        stateSchema: z.object({ triggers: z.array(triggerMetadataSchema), selectedCalls: z.array(z.string()) }),
        apply: (state, event) => {
            if (event.type === 'tool/call') {
                if (event.data.name !== TASK_TOOL_NAME)
                    return state;
                try {
                    if (!authorizeTaskArguments(binding, JSON.parse(event.data.arguments)))
                        return state;
                    return { ...state, selectedCalls: [...state.selectedCalls, event.data.callId] };
                }
                catch {
                    return state;
                }
            }
            if (event.type !== 'tool/result' || !state.selectedCalls.includes(event.data.message?.toolCallId))
                return state;
            const result = metadataFromTaskTrigger(binding, event);
            return result === undefined ? state : { ...state, triggers: [...state.triggers, result] };
        },
        wire: { viewSchema: z.object({ triggers: z.array(triggerMetadataSchema) }), view: (state) => ({ triggers: state.triggers }) },
    });
}
//# sourceMappingURL=runtime.js.map
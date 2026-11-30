import type { Context } from '@deepseek-ai/cordis';
import type { SessionEvent } from '@deepseek-ai/dsh-session';
import { type SchedulerBinding, type SchedulerTriggerMetadata } from './contracts.ts';
export declare const TASK_TOOL_NAME = "mcp__testlab_scheduler__run_task_now";
export declare const SCHEDULER_PROJECTION_KEY = "scheduler-runs";
export declare function authorizeTaskArguments(binding: SchedulerBinding, value: unknown): boolean;
export declare function metadataFromTaskTrigger(binding: SchedulerBinding, event: SessionEvent): SchedulerTriggerMetadata | undefined;
export declare function registerSchedulerProjection(ctx: Context, binding: SchedulerBinding): any;
//# sourceMappingURL=runtime.d.ts.map
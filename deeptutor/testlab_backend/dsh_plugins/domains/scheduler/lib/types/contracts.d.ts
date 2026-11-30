import { z } from 'zod';
export declare const runtimeBindingSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.scheduler.runtime.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    sessionId: z.ZodString;
    taskId: z.ZodUUID;
    targetType: z.ZodLiteral<"test_scenarios">;
}, z.core.$strict>;
export type SchedulerBinding = z.infer<typeof runtimeBindingSchema>;
export declare const triggerMetadataSchema: z.ZodObject<{
    schema: z.ZodLiteral<"scheduler/task-trigger.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    taskId: z.ZodUUID;
    toolCallId: z.ZodString;
    outcome: z.ZodEnum<{
        triggered: "triggered";
        rejected: "rejected";
    }>;
    recordType: z.ZodLiteral<"ScheduledTaskRun">;
    scheduleRunId: z.ZodNullable<z.ZodUUID>;
    roundNo: z.ZodNumber;
}, z.core.$strict>;
export type SchedulerTriggerMetadata = z.infer<typeof triggerMetadataSchema>;
export declare function parseSchedulerBinding(value: unknown): Readonly<SchedulerBinding>;
//# sourceMappingURL=contracts.d.ts.map
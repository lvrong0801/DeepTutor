import { z } from 'zod';
export declare const runtimeBindingSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.infra.runtime.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    sessionId: z.ZodString;
    targetId: z.ZodUUID;
    targetName: z.ZodString;
    workspaceRoot: z.ZodString;
    databaseFile: z.ZodString;
    queryMaxBytes: z.ZodDefault<z.ZodNumber>;
}, z.core.$strict>;
export type InfraBinding = z.infer<typeof runtimeBindingSchema>;
export declare const queryResultSchema: z.ZodObject<{
    schema: z.ZodLiteral<"infra/sql-result.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    targetId: z.ZodUUID;
    targetName: z.ZodString;
    toolCallId: z.ZodString;
    outcome: z.ZodEnum<{
        completed: "completed";
        failed: "failed";
    }>;
    rowCount: z.ZodNumber;
    columns: z.ZodArray<z.ZodString>;
    truncated: z.ZodBoolean;
    allowWrite: z.ZodLiteral<false>;
}, z.core.$strict>;
export type InfraQueryResult = z.infer<typeof queryResultSchema>;
export declare function parseInfraBinding(value: unknown): Readonly<InfraBinding>;
//# sourceMappingURL=contracts.d.ts.map
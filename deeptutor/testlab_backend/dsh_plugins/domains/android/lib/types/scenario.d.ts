import { z } from 'zod';
import type { Context } from '@deepseek-ai/cordis';
import type { SessionEvent } from '@deepseek-ai/dsh-session';
import type { AndroidBinding } from './contracts.ts';
export declare const SCENARIO_TOOL_NAME = "mcp__testlab_android__execute_android_scenario";
export declare const SCENARIO_PROJECTION_KEY = "android-scenario-runs";
declare const runSchema: z.ZodObject<{
    schema: z.ZodLiteral<"android/scenario-run.v1">;
    runId: z.ZodUUID;
    scenarioId: z.ZodUUID;
    identifier: z.ZodString;
    outcome: z.ZodEnum<{
        cancelled: "cancelled";
        completed: "completed";
        failed: "failed";
    }>;
    totalTests: z.ZodNumber;
    passedTests: z.ZodNumber;
    failedTests: z.ZodNumber;
    skippedTests: z.ZodNumber;
    durationMs: z.ZodNullable<z.ZodNumber>;
    errorMessage: z.ZodNullable<z.ZodString>;
    toolCallId: z.ZodString;
}, z.core.$strict>;
export type AndroidScenarioRun = z.infer<typeof runSchema>;
export declare function authorizeScenarioArguments(binding: AndroidBinding, value: unknown): boolean;
export declare function scenarioMetadataFromToolRun(binding: AndroidBinding, event: SessionEvent, scenarioId: string): AndroidScenarioRun | undefined;
export declare function registerAndroidScenarioProjection(ctx: Context, binding: AndroidBinding): any;
export {};
//# sourceMappingURL=scenario.d.ts.map
import { z } from 'zod';
import type { Context } from '@deepseek-ai/cordis';
import type { SessionEvent } from '@deepseek-ai/dsh-session';
import type { AndroidBinding } from './contracts.ts';
export declare const SCRIPT_TOOL_NAME = "mcp__testlab_android__execute_android_script";
export declare const SCRIPT_PROJECTION_KEY = "android-script-executions";
declare const runSchema: z.ZodObject<{
    schema: z.ZodLiteral<"android/script-execution.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    toolCallId: z.ZodString;
    deviceId: z.ZodString;
    scriptName: z.ZodString;
    outcome: z.ZodEnum<{
        completed: "completed";
        failed: "failed";
    }>;
    returnCode: z.ZodNullable<z.ZodNumber>;
    durationMs: z.ZodNullable<z.ZodNumber>;
    errorMessage: z.ZodNullable<z.ZodString>;
    reportAttached: z.ZodBoolean;
}, z.core.$strict>;
export type AndroidScriptRun = z.infer<typeof runSchema>;
/** Validate the existing tool's input before its real Python/Vitest process starts. */
export declare function authorizeScriptArguments(binding: AndroidBinding, value: unknown): boolean;
export declare function scriptMetadataFromToolRun(binding: AndroidBinding, event: SessionEvent, deviceId: string): AndroidScriptRun | undefined;
export declare function registerAndroidScriptProjection(ctx: Context, binding: AndroidBinding): any;
export {};
//# sourceMappingURL=script.d.ts.map
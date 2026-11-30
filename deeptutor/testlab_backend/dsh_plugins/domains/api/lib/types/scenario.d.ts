import { z } from 'zod';
import type { Context } from '@deepseek-ai/cordis';
import type { SessionEvent } from '@deepseek-ai/dsh-session';
import type { ApiRuntimeBinding } from './contracts.ts';
export declare const API_SCENARIO_RUN_SCHEMA = "api/scenario-run.v1";
export declare const API_SCENARIO_PROJECTION = "api-scenarios";
export declare const SCENARIO_TOOL_NAME = "mcp__testlab_api__execute_scenario";
declare const runMetadataSchema: z.ZodObject<{
    schema: z.ZodLiteral<"api/scenario-run.v1">;
    scenarioId: z.ZodUUID;
    projectId: z.ZodUUID;
    runId: z.ZodUUID;
    identifier: z.ZodString;
    status: z.ZodEnum<{
        completed: "completed";
        failed: "failed";
    }>;
    totalSteps: z.ZodNumber;
    passedSteps: z.ZodNumber;
    failedSteps: z.ZodNumber;
    durationMs: z.ZodNullable<z.ZodNumber>;
    steps: z.ZodArray<z.ZodObject<{
        order: z.ZodNumber;
        status: z.ZodString;
        durationMs: z.ZodNullable<z.ZodNumber>;
        errorMessage: z.ZodNullable<z.ZodString>;
    }, z.core.$strict>>;
    toolCallId: z.ZodString;
}, z.core.$strict>;
export type ApiScenarioRunMetadata = z.infer<typeof runMetadataSchema>;
export type ScenarioBinding = {
    schema: string;
    projectId: string;
    scenarioId: string;
};
type ScenarioIdentity = Pick<ScenarioBinding, 'projectId' | 'scenarioId'>;
/** Validate only the existing execute_scenario choices, never its business execution. */
export declare function boundScenarioForArguments(value: unknown, binding: ApiRuntimeBinding): ScenarioBinding | undefined;
export declare function scenarioMetadataFromToolRun(binding: ScenarioIdentity, event: SessionEvent): ApiScenarioRunMetadata | undefined;
/** A pure tool/call -> tool/result fold; no closure state or side entrances. */
export declare function registerScenarioProjection(ctx: Context, input: ScenarioBinding | readonly ScenarioBinding[]): any;
export {};
//# sourceMappingURL=scenario.d.ts.map
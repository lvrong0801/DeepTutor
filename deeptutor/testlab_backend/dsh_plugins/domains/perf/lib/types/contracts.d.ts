import { z } from 'zod';
export declare const DOMAIN_ID = "perf";
export declare const PLUGIN_ID = "testlab-domain-perf";
export declare const DOMAIN_PROTOCOL = "testlab.domain.v1";
export declare const RUNTIME_PROTOCOL = "testlab.perf.runtime.v1";
export declare const PLAN_SCHEMA = "perf/plan.v1";
export declare const PROJECTION_KEY = "perf-plans";
export declare const MODELS: {
    readonly 'Deepseek-V4.1-Flash': {
        readonly totalLimit: 1024;
        readonly perKeyLimit: 256;
    };
    readonly 'GLM-5.3': {
        readonly totalLimit: 512;
        readonly perKeyLimit: 256;
    };
    readonly 'Kimi-K3': {
        readonly totalLimit: 128;
        readonly perKeyLimit: 64;
    };
    readonly 'Qwen3.8-27B': {
        readonly totalLimit: 256;
        readonly perKeyLimit: 128;
    };
};
export declare const runtimeBindingSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.perf.runtime.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    sessionId: z.ZodString;
    modelId: z.ZodEnum<{
        "Deepseek-V4.1-Flash": "Deepseek-V4.1-Flash";
        "GLM-5.3": "GLM-5.3";
        "Kimi-K3": "Kimi-K3";
        "Qwen3.8-27B": "Qwen3.8-27B";
    }>;
    keyCount: z.ZodNumber;
    runner: z.ZodLiteral<"aliyun-pressure-host">;
    tiers: z.ZodArray<z.ZodNumber>;
    purpose: z.ZodDefault<z.ZodEnum<{
        baseline: "baseline";
        choke: "choke";
    }>>;
    outputRoot: z.ZodString;
    durationSeconds: z.ZodDefault<z.ZodNumber>;
}, z.core.$strict>;
export type PerfBinding = z.infer<typeof runtimeBindingSchema>;
export declare const perfPlanMetadataSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.domain.v1">;
    domain: z.ZodLiteral<"perf">;
    plugin: z.ZodLiteral<"testlab-domain-perf">;
    schema: z.ZodLiteral<"perf/plan.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    toolCallId: z.ZodString;
    rootCallId: z.ZodString;
    outcome: z.ZodLiteral<"plan_created">;
    modelId: z.ZodString;
    runner: z.ZodLiteral<"aliyun-pressure-host">;
    keyCount: z.ZodNumber;
    cap: z.ZodNumber;
    tiers: z.ZodArray<z.ZodObject<{
        requested: z.ZodNumber;
        concurrency: z.ZodNumber;
        keyCount: z.ZodNumber;
        shards: z.ZodArray<z.ZodNumber>;
    }, z.core.$strict>>;
    durationSeconds: z.ZodNumber;
    view: z.ZodObject<{
        kind: z.ZodLiteral<"perf-plan">;
        mode: z.ZodLiteral<"plan_only">;
        remoteExecution: z.ZodLiteral<false>;
        noCredentialsEmitted: z.ZodLiteral<true>;
    }, z.core.$strict>;
}, z.core.$strict>;
export type PerfPlanMetadata = z.infer<typeof perfPlanMetadataSchema>;
export type PerfProjectionState = {
    plans: number;
    latestCap: number | undefined;
};
export declare class PerfDomainError extends Error {
    readonly code: 'invalid_input' | 'permission_denied' | 'cancelled';
    constructor(code: PerfDomainError['code'], message: string);
}
export declare function parsePerfBinding(value: unknown): Readonly<PerfBinding>;
//# sourceMappingURL=contracts.d.ts.map
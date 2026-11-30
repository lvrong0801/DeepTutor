import { z } from 'zod';
export declare const DOMAIN_ID = "android";
export declare const PLUGIN_ID = "testlab-domain-android";
export declare const DOMAIN_PROTOCOL = "testlab.domain.v1";
export declare const RUNTIME_PROTOCOL = "testlab.android.runtime.v1";
export declare const CATALOG_SCHEMA = "android/device-catalog.v1";
export declare const PROJECTION_KEY = "android-devices";
export declare const runtimeBindingSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.android.runtime.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    sessionId: z.ZodString;
    executable: z.ZodString;
    auditFile: z.ZodString;
    deviceIds: z.ZodDefault<z.ZodArray<z.ZodString>>;
    scriptWorkspace: z.ZodOptional<z.ZodString>;
    scenarioIds: z.ZodDefault<z.ZodArray<z.ZodUUID>>;
    scriptTimeoutSeconds: z.ZodDefault<z.ZodNumber>;
    timeoutMs: z.ZodDefault<z.ZodNumber>;
    outputMaxBytes: z.ZodDefault<z.ZodNumber>;
    maxConcurrent: z.ZodDefault<z.ZodNumber>;
}, z.core.$strict>;
export type AndroidBinding = z.infer<typeof runtimeBindingSchema>;
export interface AndroidDevice {
    id: string;
    state: string;
    model: string | null;
}
export declare const catalogMetadataSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.domain.v1">;
    domain: z.ZodLiteral<"android">;
    plugin: z.ZodLiteral<"testlab-domain-android">;
    schema: z.ZodLiteral<"android/device-catalog.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    toolCallId: z.ZodString;
    rootCallId: z.ZodString;
    outcome: z.ZodLiteral<"device_catalog">;
    recordedAt: z.ZodISODateTime;
    devices: z.ZodArray<z.ZodObject<{
        id: z.ZodString;
        state: z.ZodString;
        model: z.ZodNullable<z.ZodString>;
    }, z.core.$strict>>;
    view: z.ZodObject<{
        kind: z.ZodLiteral<"android-device-catalog">;
        count: z.ZodNumber;
        sourceOfTruth: z.ZodLiteral<"adb">;
        command: z.ZodLiteral<"devices -l">;
    }, z.core.$strict>;
}, z.core.$strict>;
export type AndroidCatalogMetadata = z.infer<typeof catalogMetadataSchema>;
export type AndroidProjectionState = {
    catalogs: number;
    lastCatalog: {
        devices: readonly AndroidDevice[];
        count: number;
    } | undefined;
};
export declare class AndroidDomainError extends Error {
    readonly code: 'invalid_input' | 'permission_denied' | 'unavailable' | 'timeout' | 'cancelled';
    constructor(code: AndroidDomainError['code'], message: string);
}
export declare function parseAndroidBinding(value: unknown): Readonly<AndroidBinding>;
//# sourceMappingURL=contracts.d.ts.map
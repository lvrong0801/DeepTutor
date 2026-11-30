import { z } from 'zod';
export declare const PLUGIN_ID = "testlab-domain-api";
export declare const DOMAIN_ID = "api";
export declare const DOMAIN_PROTOCOL = "testlab.domain.v1";
export declare const RUNTIME_PROTOCOL = "testlab.api.runtime.v1";
export declare const REQUEST_SCHEMA = "api/http-request.v1";
export declare const PROJECTION_KEY = "api-test";
export declare const PROJECTION_VERSION = 1;
export declare const METHODS: readonly ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"];
export type JsonValue = string | number | boolean | null | JsonValue[] | {
    [key: string]: JsonValue;
};
declare const method: z.ZodEnum<{
    GET: "GET";
    POST: "POST";
    PUT: "PUT";
    PATCH: "PATCH";
    DELETE: "DELETE";
    HEAD: "HEAD";
    OPTIONS: "OPTIONS";
}>;
declare const targetSchema: z.ZodObject<{
    origin: z.ZodURL;
    pathPrefix: z.ZodString;
    methods: z.ZodArray<z.ZodEnum<{
        GET: "GET";
        POST: "POST";
        PUT: "PUT";
        PATCH: "PATCH";
        DELETE: "DELETE";
        HEAD: "HEAD";
        OPTIONS: "OPTIONS";
    }>>;
}, z.core.$strict>;
export declare const runtimeBindingSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.api.runtime.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    sessionId: z.ZodString;
    auditFile: z.ZodString;
    targets: z.ZodArray<z.ZodObject<{
        origin: z.ZodURL;
        pathPrefix: z.ZodString;
        methods: z.ZodArray<z.ZodEnum<{
            GET: "GET";
            POST: "POST";
            PUT: "PUT";
            PATCH: "PATCH";
            DELETE: "DELETE";
            HEAD: "HEAD";
            OPTIONS: "OPTIONS";
        }>>;
    }, z.core.$strict>>;
    timeoutMs: z.ZodDefault<z.ZodNumber>;
    scenarios: z.ZodDefault<z.ZodArray<z.ZodObject<{
        scenarioId: z.ZodUUID;
        projectId: z.ZodString;
    }, z.core.$strict>>>;
    responseMaxBytes: z.ZodDefault<z.ZodNumber>;
    maxConcurrent: z.ZodDefault<z.ZodNumber>;
}, z.core.$strict>;
export type ApiRuntimeBinding = z.infer<typeof runtimeBindingSchema>;
export type ApiTarget = z.infer<typeof targetSchema>;
export type ApiMethod = z.infer<typeof method>;
export type ApiProjectionState = {
    requests: readonly ApiRequestResult[];
};
export declare const requestResultSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.domain.v1">;
    domain: z.ZodLiteral<"api">;
    plugin: z.ZodLiteral<"testlab-domain-api">;
    schema: z.ZodLiteral<"api/http-request.v1">;
    runId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
    sessionSeq: z.ZodNumber;
    toolCallId: z.ZodString;
    rootCallId: z.ZodString;
    method: z.ZodEnum<{
        GET: "GET";
        POST: "POST";
        PUT: "PUT";
        PATCH: "PATCH";
        DELETE: "DELETE";
        HEAD: "HEAD";
        OPTIONS: "OPTIONS";
    }>;
    url: z.ZodURL;
    statusCode: z.ZodNumber;
    outcome: z.ZodLiteral<"http_response">;
    elapsedMs: z.ZodNumber;
    contentType: z.ZodString;
    headers: z.ZodRecord<z.ZodString, z.ZodString>;
    body: z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>;
    truncated: z.ZodBoolean;
    recordedAt: z.ZodISODateTime;
    requestDigest: z.ZodString;
    view: z.ZodObject<{
        kind: z.ZodLiteral<"api-http-request">;
        path: z.ZodString;
        ok: z.ZodBoolean;
        sourceOfTruth: z.ZodLiteral<"actual_http">;
    }, z.core.$strict>;
}, z.core.$strict>;
export type ApiRequestResult = z.infer<typeof requestResultSchema>;
export declare class ApiDomainError extends Error {
    readonly code: 'invalid_input' | 'permission_denied' | 'redirect_denied' | 'too_large' | 'timeout' | 'cancelled' | 'unavailable';
    constructor(code: ApiDomainError['code'], message: string);
}
export declare function parseRuntimeBinding(value: unknown): Readonly<ApiRuntimeBinding>;
export declare function projectionObservations(events: readonly ApiRequestResult[]): ApiProjectionState;
export {};
//# sourceMappingURL=contracts.d.ts.map
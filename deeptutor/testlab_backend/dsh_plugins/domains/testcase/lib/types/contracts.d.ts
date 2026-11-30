import { z } from 'zod';
export declare const PLUGIN_ID = "testlab-domain-testcase";
export declare const DOMAIN_ID = "testcase";
export declare const PROVIDER_PROTOCOL = "testlab.provider.v1";
export declare const DOMAIN_PROTOCOL = "testlab.domain.v1";
export declare const RUNTIME_PROTOCOL = "testlab.runtime.v1";
export declare const TESTCASE_SCHEMA = "testcase/chat-turn.v1";
export declare const PROJECTION_KEY = "testcase";
export declare const PROJECTION_VERSION = 1;
export declare const PRIORITIES: readonly ["low", "medium", "high", "critical"];
export declare const CASE_STATES: readonly ["new", "review_pending", "reviewed", "not_run", "passed", "failed", "blocked", "skipped"];
export declare const CASE_TYPES: readonly ["acceptance", "accessibility", "compatibility", "destructive", "functional", "other", "performance", "regression", "security", "smoke_sanity", "usability"];
export declare const AUTOMATION_STATES: readonly ["not_automated", "automated", "in_progress", "obsolete"];
export declare const TEMPLATES: readonly ["test_case", "test_case_bdd"];
export declare const TOOL_NAMES: readonly ["testcase_case_lookup", "testcase_case_create", "testcase_case_update"];
export type TestcaseOperation = 'testcase.case.lookup' | 'testcase.case.create' | 'testcase.case.update';
export type ProviderErrorCode = 'invalid_input' | 'permission_denied' | 'approval_required' | 'not_found' | 'conflict' | 'unavailable' | 'timeout' | 'cancelled' | 'internal';
export type JsonValue = string | number | boolean | null | JsonValue[] | {
    [key: string]: JsonValue;
};
/** Trimmed input, preserving explicit nulls for replacement fields. */
export declare function cleanText(value: string | null | undefined, field: string, max: number): string | null | undefined;
export declare class TestcaseDomainError extends Error {
    readonly code: ProviderErrorCode | 'protocol_error' | 'write_outcome_unknown';
    constructor(message: string, code?: ProviderErrorCode | 'protocol_error' | 'write_outcome_unknown');
}
export declare const testStepSchema: z.ZodObject<{
    id: z.ZodString;
    step_number: z.ZodNumber;
    action: z.ZodString;
    expected_result: z.ZodNullable<z.ZodString>;
}, z.core.$strict>;
/** Exactly the supported TestCaseInfo white list. No ORM-only dataset or extra keys. */
export declare const testCaseSchema: z.ZodObject<{
    id: z.ZodString;
    identifier: z.ZodString;
    project_id: z.ZodString;
    folder_id: z.ZodNullable<z.ZodString>;
    name: z.ZodString;
    description: z.ZodNullable<z.ZodString>;
    preconditions: z.ZodNullable<z.ZodString>;
    priority: z.ZodEnum<{
        low: "low";
        medium: "medium";
        high: "high";
        critical: "critical";
    }>;
    state: z.ZodEnum<{
        new: "new";
        review_pending: "review_pending";
        reviewed: "reviewed";
        not_run: "not_run";
        passed: "passed";
        failed: "failed";
        blocked: "blocked";
        skipped: "skipped";
    }>;
    test_case_type: z.ZodEnum<{
        acceptance: "acceptance";
        accessibility: "accessibility";
        compatibility: "compatibility";
        destructive: "destructive";
        functional: "functional";
        other: "other";
        performance: "performance";
        regression: "regression";
        security: "security";
        smoke_sanity: "smoke_sanity";
        usability: "usability";
    }>;
    template: z.ZodEnum<{
        test_case: "test_case";
        test_case_bdd: "test_case_bdd";
    }>;
    feature: z.ZodNullable<z.ZodString>;
    scenario: z.ZodNullable<z.ZodString>;
    background: z.ZodNullable<z.ZodString>;
    automation_status: z.ZodEnum<{
        not_automated: "not_automated";
        automated: "automated";
        in_progress: "in_progress";
        obsolete: "obsolete";
    }>;
    custom_fields: z.ZodNullable<z.ZodRecord<z.ZodString, z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
    issues: z.ZodNullable<z.ZodArray<z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
    owner_id: z.ZodNullable<z.ZodString>;
    created_by: z.ZodString;
    last_updated_by: z.ZodNullable<z.ZodString>;
    version: z.ZodNumber;
    created_at: z.ZodNullable<z.ZodString>;
    updated_at: z.ZodNullable<z.ZodString>;
    steps: z.ZodArray<z.ZodObject<{
        id: z.ZodString;
        step_number: z.ZodNumber;
        action: z.ZodString;
        expected_result: z.ZodNullable<z.ZodString>;
    }, z.core.$strict>>;
    tags: z.ZodArray<z.ZodString>;
}, z.core.$strict>;
export type TestCaseDto = z.infer<typeof testCaseSchema>;
export declare function parseTestCase(value: unknown, projectId: string): TestCaseDto;
export declare const lookupArgumentsSchema: z.ZodObject<{
    id: z.ZodOptional<z.ZodString>;
    identifier: z.ZodOptional<z.ZodString>;
}, z.core.$strict>;
export type LookupArguments = z.infer<typeof lookupArgumentsSchema>;
export declare const createArgumentsSchema: z.ZodPipe<z.ZodObject<{
    name: z.ZodString;
    description: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    preconditions: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    priority: z.ZodDefault<z.ZodEnum<{
        low: "low";
        medium: "medium";
        high: "high";
        critical: "critical";
    }>>;
    status: z.ZodDefault<z.ZodEnum<{
        new: "new";
        review_pending: "review_pending";
        reviewed: "reviewed";
        not_run: "not_run";
        passed: "passed";
        failed: "failed";
        blocked: "blocked";
        skipped: "skipped";
    }>>;
    case_type: z.ZodDefault<z.ZodEnum<{
        acceptance: "acceptance";
        accessibility: "accessibility";
        compatibility: "compatibility";
        destructive: "destructive";
        functional: "functional";
        other: "other";
        performance: "performance";
        regression: "regression";
        security: "security";
        smoke_sanity: "smoke_sanity";
        usability: "usability";
    }>>;
    template: z.ZodDefault<z.ZodEnum<{
        test_case: "test_case";
        test_case_bdd: "test_case_bdd";
    }>>;
    test_case_steps: z.ZodOptional<z.ZodArray<z.ZodObject<{
        step: z.ZodString;
        result: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    }, z.core.$strict>>>;
    feature: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    scenario: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    background: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    automation_status: z.ZodDefault<z.ZodEnum<{
        not_automated: "not_automated";
        automated: "automated";
        in_progress: "in_progress";
        obsolete: "obsolete";
    }>>;
    custom_fields: z.ZodOptional<z.ZodNullable<z.ZodRecord<z.ZodString, z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>>;
    issues: z.ZodOptional<z.ZodNullable<z.ZodArray<z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>>;
    tags: z.ZodDefault<z.ZodArray<z.ZodString>>;
}, z.core.$strict>, z.ZodTransform<{
    test_case_steps?: {
        step: string;
        result?: string | null | undefined;
    }[] | undefined;
    name: string;
    priority: "low" | "medium" | "high" | "critical";
    status: "new" | "review_pending" | "reviewed" | "not_run" | "passed" | "failed" | "blocked" | "skipped";
    case_type: "acceptance" | "accessibility" | "compatibility" | "destructive" | "functional" | "other" | "performance" | "regression" | "security" | "smoke_sanity" | "usability";
    template: "test_case" | "test_case_bdd";
    automation_status: "not_automated" | "automated" | "in_progress" | "obsolete";
    tags: string[];
    description?: string | null | undefined;
    preconditions?: string | null | undefined;
    feature?: string | null | undefined;
    scenario?: string | null | undefined;
    background?: string | null | undefined;
    custom_fields?: Record<string, JsonValue> | null | undefined;
    issues?: JsonValue[] | null | undefined;
}, {
    name: string;
    priority: "low" | "medium" | "high" | "critical";
    status: "new" | "review_pending" | "reviewed" | "not_run" | "passed" | "failed" | "blocked" | "skipped";
    case_type: "acceptance" | "accessibility" | "compatibility" | "destructive" | "functional" | "other" | "performance" | "regression" | "security" | "smoke_sanity" | "usability";
    template: "test_case" | "test_case_bdd";
    automation_status: "not_automated" | "automated" | "in_progress" | "obsolete";
    tags: string[];
    description?: string | null | undefined;
    preconditions?: string | null | undefined;
    test_case_steps?: {
        step: string;
        result?: string | null | undefined;
    }[] | undefined;
    feature?: string | null | undefined;
    scenario?: string | null | undefined;
    background?: string | null | undefined;
    custom_fields?: Record<string, JsonValue> | null | undefined;
    issues?: JsonValue[] | null | undefined;
}>>;
export type CreateArguments = z.infer<typeof createArgumentsSchema>;
export declare const updateArgumentsSchema: z.ZodPipe<z.ZodObject<{
    id: z.ZodString;
    expected_version: z.ZodNumber;
    folder_id: z.ZodOptional<z.ZodNever>;
    name: z.ZodOptional<z.ZodString>;
    description: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    preconditions: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    priority: z.ZodOptional<z.ZodEnum<{
        low: "low";
        medium: "medium";
        high: "high";
        critical: "critical";
    }>>;
    status: z.ZodOptional<z.ZodEnum<{
        new: "new";
        review_pending: "review_pending";
        reviewed: "reviewed";
        not_run: "not_run";
        passed: "passed";
        failed: "failed";
        blocked: "blocked";
        skipped: "skipped";
    }>>;
    case_type: z.ZodOptional<z.ZodEnum<{
        acceptance: "acceptance";
        accessibility: "accessibility";
        compatibility: "compatibility";
        destructive: "destructive";
        functional: "functional";
        other: "other";
        performance: "performance";
        regression: "regression";
        security: "security";
        smoke_sanity: "smoke_sanity";
        usability: "usability";
    }>>;
    test_case_steps: z.ZodOptional<z.ZodArray<z.ZodObject<{
        step: z.ZodString;
        result: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    }, z.core.$strict>>>;
    feature: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    scenario: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    background: z.ZodOptional<z.ZodNullable<z.ZodString>>;
    automation_status: z.ZodOptional<z.ZodEnum<{
        not_automated: "not_automated";
        automated: "automated";
        in_progress: "in_progress";
        obsolete: "obsolete";
    }>>;
    custom_fields: z.ZodOptional<z.ZodNullable<z.ZodRecord<z.ZodString, z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>>;
    issues: z.ZodOptional<z.ZodNullable<z.ZodArray<z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>>;
    tags: z.ZodOptional<z.ZodArray<z.ZodString>>;
}, z.core.$strict>, z.ZodTransform<{
    test_case_steps?: {
        step: string;
        result?: string | null | undefined;
    }[] | undefined;
    id: string;
    expected_version: number;
    folder_id?: undefined;
    name?: string | undefined;
    description?: string | null | undefined;
    preconditions?: string | null | undefined;
    priority?: "low" | "medium" | "high" | "critical" | undefined;
    status?: "new" | "review_pending" | "reviewed" | "not_run" | "passed" | "failed" | "blocked" | "skipped" | undefined;
    case_type?: "acceptance" | "accessibility" | "compatibility" | "destructive" | "functional" | "other" | "performance" | "regression" | "security" | "smoke_sanity" | "usability" | undefined;
    feature?: string | null | undefined;
    scenario?: string | null | undefined;
    background?: string | null | undefined;
    automation_status?: "not_automated" | "automated" | "in_progress" | "obsolete" | undefined;
    custom_fields?: Record<string, JsonValue> | null | undefined;
    issues?: JsonValue[] | null | undefined;
    tags?: string[] | undefined;
}, {
    id: string;
    expected_version: number;
    folder_id?: undefined;
    name?: string | undefined;
    description?: string | null | undefined;
    preconditions?: string | null | undefined;
    priority?: "low" | "medium" | "high" | "critical" | undefined;
    status?: "new" | "review_pending" | "reviewed" | "not_run" | "passed" | "failed" | "blocked" | "skipped" | undefined;
    case_type?: "acceptance" | "accessibility" | "compatibility" | "destructive" | "functional" | "other" | "performance" | "regression" | "security" | "smoke_sanity" | "usability" | undefined;
    test_case_steps?: {
        step: string;
        result?: string | null | undefined;
    }[] | undefined;
    feature?: string | null | undefined;
    scenario?: string | null | undefined;
    background?: string | null | undefined;
    automation_status?: "not_automated" | "automated" | "in_progress" | "obsolete" | undefined;
    custom_fields?: Record<string, JsonValue> | null | undefined;
    issues?: JsonValue[] | null | undefined;
    tags?: string[] | undefined;
}>>;
export type UpdateArguments = z.infer<typeof updateArgumentsSchema>;
export declare const providerRequestSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.provider.v1">;
    requestId: z.ZodUUID;
    toolCallId: z.ZodString;
    idempotencyKey: z.ZodUUID;
    binding: z.ZodObject<{
        runId: z.ZodString;
        sessionId: z.ZodString;
        domain: z.ZodLiteral<"testcase">;
        projectId: z.ZodString;
        userId: z.ZodString;
    }, z.core.$strict>;
    operation: z.ZodEnum<{
        "testcase.case.lookup": "testcase.case.lookup";
        "testcase.case.create": "testcase.case.create";
        "testcase.case.update": "testcase.case.update";
        "testcase.case.reconcile": "testcase.case.reconcile";
    }>;
    arguments: z.ZodUnknown;
}, z.core.$strict>;
export type ProviderRequest = z.infer<typeof providerRequestSchema>;
export declare const providerReplySchema: z.ZodDiscriminatedUnion<[z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.provider.v1">;
    requestId: z.ZodUUID;
    outcome: z.ZodLiteral<"committed">;
    testCase: z.ZodUnknown;
}, z.core.$strict>, z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.provider.v1">;
    requestId: z.ZodUUID;
    outcome: z.ZodLiteral<"pending">;
    operation: z.ZodString;
    idempotencyKey: z.ZodUUID;
}, z.core.$strict>, z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.provider.v1">;
    requestId: z.ZodUUID;
    outcome: z.ZodLiteral<"unknown">;
    operation: z.ZodString;
    idempotencyKey: z.ZodUUID;
}, z.core.$strict>], "outcome">;
export type ProviderReply = z.infer<typeof providerReplySchema>;
export type ProviderResponse = {
    outcome: 'committed';
    response: {
        testCase: TestCaseDto;
    };
} | {
    outcome: 'pending' | 'unknown';
};
export declare const runtimeBindingSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.runtime.v1">;
    domain: z.ZodLiteral<"testcase">;
    runId: z.ZodString;
    sessionId: z.ZodString;
    projectId: z.ZodString;
    userId: z.ZodString;
}, z.core.$strict>;
export type SessionRuntimeBinding = z.infer<typeof runtimeBindingSchema>;
export declare const sessionBindingSchema: z.ZodObject<{
    metadata: z.ZodObject<{
        protocol: z.ZodLiteral<"testlab.runtime.v1">;
        domain: z.ZodLiteral<"testcase">;
        runId: z.ZodString;
        sessionId: z.ZodString;
        projectId: z.ZodString;
        userId: z.ZodString;
    }, z.core.$strict>;
    sessionIds: z.ZodArray<z.ZodString>;
}, z.core.$strict>;
export declare const domainBindingSchema: z.ZodObject<{
    bindings: z.ZodArray<z.ZodObject<{
        metadata: z.ZodObject<{
            protocol: z.ZodLiteral<"testlab.runtime.v1">;
            domain: z.ZodLiteral<"testcase">;
            runId: z.ZodString;
            sessionId: z.ZodString;
            projectId: z.ZodString;
            userId: z.ZodString;
        }, z.core.$strict>;
        sessionIds: z.ZodArray<z.ZodString>;
    }, z.core.$strict>>;
    provider: z.ZodObject<{
        id: z.ZodString;
        endpoint: z.ZodURL;
        requestTimeoutMs: z.ZodDefault<z.ZodNumber>;
        reconciliationTimeoutMs: z.ZodDefault<z.ZodNumber>;
    }, z.core.$strict>;
    bridge: z.ZodOptional<z.ZodObject<{
        endpoint: z.ZodURL;
        requestTimeoutMs: z.ZodNumber;
        queueLimit: z.ZodDefault<z.ZodNumber>;
    }, z.core.$strict>>;
}, z.core.$strict>;
export type DomainBinding = z.infer<typeof domainBindingSchema>;
export type DomainConfig = DomainBinding & {
    readonly authorize?: (operation: TestcaseOperation) => Promise<{
        authorization: string;
    }>;
    readonly bridgeAuthorization?: string;
    readonly fetch?: typeof fetch;
};
/** One operation record's presentation payload. This is retained inside native tool/result.meta. */
export interface TestcaseOperationMeta {
    readonly protocol: typeof DOMAIN_PROTOCOL;
    readonly domain: typeof DOMAIN_ID;
    readonly plugin: typeof PLUGIN_ID;
    readonly runId: string;
    readonly schema: typeof TESTCASE_SCHEMA;
    readonly eventType: 'testcase/case.read' | 'testcase/case.saved';
    readonly operation: TestcaseOperation;
    readonly argument_digest: string;
    readonly sessionSeq: -1;
    readonly toolCallId: string;
    readonly rootCallId: string;
    readonly correlationId: string;
    readonly recordedAt: string;
    readonly data: {
        readonly testCase: TestCaseDto;
    };
    readonly view: TestcaseView;
}
export interface TestcaseView {
    readonly kind: 'testcase-case';
    readonly eventType: 'testcase/case.read' | 'testcase/case.saved';
    readonly operation: TestcaseOperation;
    readonly testCase: TestCaseDto;
    readonly sourceOfTruth: 'postgresql';
    readonly recorded: 'in_memory_committed';
}
export declare const viewSchema: z.ZodType<TestcaseView>;
export interface TestcaseOperationRecord {
    readonly seq: number;
    readonly eventType: 'testcase/case.read' | 'testcase/case.saved';
    readonly operation: TestcaseOperation;
    readonly toolCallId: string;
    readonly rootCallId: string;
    readonly testCase: TestCaseDto;
}
export declare const operationRecordSchema: z.ZodType<TestcaseOperationRecord>;
export declare const testcaseStateSchema: z.ZodObject<{
    schema: z.ZodLiteral<"testcase/chat-turn.v1">;
    latestSaved: z.ZodNullable<z.ZodObject<{
        id: z.ZodString;
        identifier: z.ZodString;
        project_id: z.ZodString;
        folder_id: z.ZodNullable<z.ZodString>;
        name: z.ZodString;
        description: z.ZodNullable<z.ZodString>;
        preconditions: z.ZodNullable<z.ZodString>;
        priority: z.ZodEnum<{
            low: "low";
            medium: "medium";
            high: "high";
            critical: "critical";
        }>;
        state: z.ZodEnum<{
            new: "new";
            review_pending: "review_pending";
            reviewed: "reviewed";
            not_run: "not_run";
            passed: "passed";
            failed: "failed";
            blocked: "blocked";
            skipped: "skipped";
        }>;
        test_case_type: z.ZodEnum<{
            acceptance: "acceptance";
            accessibility: "accessibility";
            compatibility: "compatibility";
            destructive: "destructive";
            functional: "functional";
            other: "other";
            performance: "performance";
            regression: "regression";
            security: "security";
            smoke_sanity: "smoke_sanity";
            usability: "usability";
        }>;
        template: z.ZodEnum<{
            test_case: "test_case";
            test_case_bdd: "test_case_bdd";
        }>;
        feature: z.ZodNullable<z.ZodString>;
        scenario: z.ZodNullable<z.ZodString>;
        background: z.ZodNullable<z.ZodString>;
        automation_status: z.ZodEnum<{
            not_automated: "not_automated";
            automated: "automated";
            in_progress: "in_progress";
            obsolete: "obsolete";
        }>;
        custom_fields: z.ZodNullable<z.ZodRecord<z.ZodString, z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
        issues: z.ZodNullable<z.ZodArray<z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
        owner_id: z.ZodNullable<z.ZodString>;
        created_by: z.ZodString;
        last_updated_by: z.ZodNullable<z.ZodString>;
        version: z.ZodNumber;
        created_at: z.ZodNullable<z.ZodString>;
        updated_at: z.ZodNullable<z.ZodString>;
        steps: z.ZodArray<z.ZodObject<{
            id: z.ZodString;
            step_number: z.ZodNumber;
            action: z.ZodString;
            expected_result: z.ZodNullable<z.ZodString>;
        }, z.core.$strict>>;
        tags: z.ZodArray<z.ZodString>;
    }, z.core.$strict>>;
    records: z.ZodArray<z.ZodType<TestcaseOperationRecord, unknown, z.core.$ZodTypeInternals<TestcaseOperationRecord, unknown>>>;
    counts: z.ZodObject<{
        reads: z.ZodNumber;
        saves: z.ZodNumber;
    }, z.core.$strict>;
}, z.core.$strict>;
export type TestcaseProjectionState = z.infer<typeof testcaseStateSchema>;
export declare const testCaseViewSchema: z.ZodObject<{
    latestSaved: z.ZodNullable<z.ZodObject<{
        id: z.ZodString;
        identifier: z.ZodString;
        project_id: z.ZodString;
        folder_id: z.ZodNullable<z.ZodString>;
        name: z.ZodString;
        description: z.ZodNullable<z.ZodString>;
        preconditions: z.ZodNullable<z.ZodString>;
        priority: z.ZodEnum<{
            low: "low";
            medium: "medium";
            high: "high";
            critical: "critical";
        }>;
        state: z.ZodEnum<{
            new: "new";
            review_pending: "review_pending";
            reviewed: "reviewed";
            not_run: "not_run";
            passed: "passed";
            failed: "failed";
            blocked: "blocked";
            skipped: "skipped";
        }>;
        test_case_type: z.ZodEnum<{
            acceptance: "acceptance";
            accessibility: "accessibility";
            compatibility: "compatibility";
            destructive: "destructive";
            functional: "functional";
            other: "other";
            performance: "performance";
            regression: "regression";
            security: "security";
            smoke_sanity: "smoke_sanity";
            usability: "usability";
        }>;
        template: z.ZodEnum<{
            test_case: "test_case";
            test_case_bdd: "test_case_bdd";
        }>;
        feature: z.ZodNullable<z.ZodString>;
        scenario: z.ZodNullable<z.ZodString>;
        background: z.ZodNullable<z.ZodString>;
        automation_status: z.ZodEnum<{
            not_automated: "not_automated";
            automated: "automated";
            in_progress: "in_progress";
            obsolete: "obsolete";
        }>;
        custom_fields: z.ZodNullable<z.ZodRecord<z.ZodString, z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
        issues: z.ZodNullable<z.ZodArray<z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
        owner_id: z.ZodNullable<z.ZodString>;
        created_by: z.ZodString;
        last_updated_by: z.ZodNullable<z.ZodString>;
        version: z.ZodNumber;
        created_at: z.ZodNullable<z.ZodString>;
        updated_at: z.ZodNullable<z.ZodString>;
        steps: z.ZodArray<z.ZodObject<{
            id: z.ZodString;
            step_number: z.ZodNumber;
            action: z.ZodString;
            expected_result: z.ZodNullable<z.ZodString>;
        }, z.core.$strict>>;
        tags: z.ZodArray<z.ZodString>;
    }, z.core.$strict>>;
    counts: z.ZodObject<{
        reads: z.ZodNumber;
        saves: z.ZodNumber;
    }, z.core.$strict>;
}, z.core.$strict>;
export type TestcaseSummaryView = z.infer<typeof testCaseViewSchema>;
export declare const domainRecordSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.domain.v1">;
    domain: z.ZodLiteral<"testcase">;
    plugin: z.ZodLiteral<"testlab-domain-testcase">;
    runId: z.ZodString;
    eventType: z.ZodEnum<{
        "testcase/case.read": "testcase/case.read";
        "testcase/case.saved": "testcase/case.saved";
    }>;
    schema: z.ZodLiteral<"testcase/chat-turn.v1">;
    toolCallId: z.ZodString;
    correlationId: z.ZodString;
    rootCallId: z.ZodString;
    operation: z.ZodEnum<{
        "testcase.case.lookup": "testcase.case.lookup";
        "testcase.case.create": "testcase.case.create";
        "testcase.case.update": "testcase.case.update";
    }>;
    argument_digest: z.ZodString;
    sessionSeq: z.ZodLiteral<-1>;
    recordedAt: z.ZodString;
    data: z.ZodObject<{
        testCase: z.ZodObject<{
            id: z.ZodString;
            identifier: z.ZodString;
            project_id: z.ZodString;
            folder_id: z.ZodNullable<z.ZodString>;
            name: z.ZodString;
            description: z.ZodNullable<z.ZodString>;
            preconditions: z.ZodNullable<z.ZodString>;
            priority: z.ZodEnum<{
                low: "low";
                medium: "medium";
                high: "high";
                critical: "critical";
            }>;
            state: z.ZodEnum<{
                new: "new";
                review_pending: "review_pending";
                reviewed: "reviewed";
                not_run: "not_run";
                passed: "passed";
                failed: "failed";
                blocked: "blocked";
                skipped: "skipped";
            }>;
            test_case_type: z.ZodEnum<{
                acceptance: "acceptance";
                accessibility: "accessibility";
                compatibility: "compatibility";
                destructive: "destructive";
                functional: "functional";
                other: "other";
                performance: "performance";
                regression: "regression";
                security: "security";
                smoke_sanity: "smoke_sanity";
                usability: "usability";
            }>;
            template: z.ZodEnum<{
                test_case: "test_case";
                test_case_bdd: "test_case_bdd";
            }>;
            feature: z.ZodNullable<z.ZodString>;
            scenario: z.ZodNullable<z.ZodString>;
            background: z.ZodNullable<z.ZodString>;
            automation_status: z.ZodEnum<{
                not_automated: "not_automated";
                automated: "automated";
                in_progress: "in_progress";
                obsolete: "obsolete";
            }>;
            custom_fields: z.ZodNullable<z.ZodRecord<z.ZodString, z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
            issues: z.ZodNullable<z.ZodArray<z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
            owner_id: z.ZodNullable<z.ZodString>;
            created_by: z.ZodString;
            last_updated_by: z.ZodNullable<z.ZodString>;
            version: z.ZodNumber;
            created_at: z.ZodNullable<z.ZodString>;
            updated_at: z.ZodNullable<z.ZodString>;
            steps: z.ZodArray<z.ZodObject<{
                id: z.ZodString;
                step_number: z.ZodNumber;
                action: z.ZodString;
                expected_result: z.ZodNullable<z.ZodString>;
            }, z.core.$strict>>;
            tags: z.ZodArray<z.ZodString>;
        }, z.core.$strict>;
    }, z.core.$strict>;
    view: z.ZodType<TestcaseView, unknown, z.core.$ZodTypeInternals<TestcaseView, unknown>>;
}, z.core.$strict>;
export declare const sessionObservationSchema: z.ZodIntersection<z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.domain.v1">;
    domain: z.ZodLiteral<"testcase">;
    plugin: z.ZodLiteral<"testlab-domain-testcase">;
    runId: z.ZodString;
    eventType: z.ZodEnum<{
        "testcase/case.read": "testcase/case.read";
        "testcase/case.saved": "testcase/case.saved";
    }>;
    schema: z.ZodLiteral<"testcase/chat-turn.v1">;
    toolCallId: z.ZodString;
    correlationId: z.ZodString;
    rootCallId: z.ZodString;
    operation: z.ZodEnum<{
        "testcase.case.lookup": "testcase.case.lookup";
        "testcase.case.create": "testcase.case.create";
        "testcase.case.update": "testcase.case.update";
    }>;
    argument_digest: z.ZodString;
    sessionSeq: z.ZodLiteral<-1>;
    recordedAt: z.ZodString;
    data: z.ZodObject<{
        testCase: z.ZodObject<{
            id: z.ZodString;
            identifier: z.ZodString;
            project_id: z.ZodString;
            folder_id: z.ZodNullable<z.ZodString>;
            name: z.ZodString;
            description: z.ZodNullable<z.ZodString>;
            preconditions: z.ZodNullable<z.ZodString>;
            priority: z.ZodEnum<{
                low: "low";
                medium: "medium";
                high: "high";
                critical: "critical";
            }>;
            state: z.ZodEnum<{
                new: "new";
                review_pending: "review_pending";
                reviewed: "reviewed";
                not_run: "not_run";
                passed: "passed";
                failed: "failed";
                blocked: "blocked";
                skipped: "skipped";
            }>;
            test_case_type: z.ZodEnum<{
                acceptance: "acceptance";
                accessibility: "accessibility";
                compatibility: "compatibility";
                destructive: "destructive";
                functional: "functional";
                other: "other";
                performance: "performance";
                regression: "regression";
                security: "security";
                smoke_sanity: "smoke_sanity";
                usability: "usability";
            }>;
            template: z.ZodEnum<{
                test_case: "test_case";
                test_case_bdd: "test_case_bdd";
            }>;
            feature: z.ZodNullable<z.ZodString>;
            scenario: z.ZodNullable<z.ZodString>;
            background: z.ZodNullable<z.ZodString>;
            automation_status: z.ZodEnum<{
                not_automated: "not_automated";
                automated: "automated";
                in_progress: "in_progress";
                obsolete: "obsolete";
            }>;
            custom_fields: z.ZodNullable<z.ZodRecord<z.ZodString, z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
            issues: z.ZodNullable<z.ZodArray<z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
            owner_id: z.ZodNullable<z.ZodString>;
            created_by: z.ZodString;
            last_updated_by: z.ZodNullable<z.ZodString>;
            version: z.ZodNumber;
            created_at: z.ZodNullable<z.ZodString>;
            updated_at: z.ZodNullable<z.ZodString>;
            steps: z.ZodArray<z.ZodObject<{
                id: z.ZodString;
                step_number: z.ZodNumber;
                action: z.ZodString;
                expected_result: z.ZodNullable<z.ZodString>;
            }, z.core.$strict>>;
            tags: z.ZodArray<z.ZodString>;
        }, z.core.$strict>;
    }, z.core.$strict>;
    view: z.ZodType<TestcaseView, unknown, z.core.$ZodTypeInternals<TestcaseView, unknown>>;
}, z.core.$strict>, z.ZodObject<{
    seq: z.ZodNumber;
    projectionKey: z.ZodLiteral<"testcase">;
    stateVersion: z.ZodLiteral<1>;
}, z.core.$strict>>;
/** Native committed record plus its position; Session identity is not in SessionEvent. */
export type TestcaseSessionObservation = z.infer<typeof sessionObservationSchema>;
export declare const domainEnvelopeWithVersionSchema: z.ZodIntersection<z.ZodIntersection<z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.domain.v1">;
    domain: z.ZodLiteral<"testcase">;
    plugin: z.ZodLiteral<"testlab-domain-testcase">;
    runId: z.ZodString;
    eventType: z.ZodEnum<{
        "testcase/case.read": "testcase/case.read";
        "testcase/case.saved": "testcase/case.saved";
    }>;
    schema: z.ZodLiteral<"testcase/chat-turn.v1">;
    toolCallId: z.ZodString;
    correlationId: z.ZodString;
    rootCallId: z.ZodString;
    operation: z.ZodEnum<{
        "testcase.case.lookup": "testcase.case.lookup";
        "testcase.case.create": "testcase.case.create";
        "testcase.case.update": "testcase.case.update";
    }>;
    argument_digest: z.ZodString;
    sessionSeq: z.ZodLiteral<-1>;
    recordedAt: z.ZodString;
    data: z.ZodObject<{
        testCase: z.ZodObject<{
            id: z.ZodString;
            identifier: z.ZodString;
            project_id: z.ZodString;
            folder_id: z.ZodNullable<z.ZodString>;
            name: z.ZodString;
            description: z.ZodNullable<z.ZodString>;
            preconditions: z.ZodNullable<z.ZodString>;
            priority: z.ZodEnum<{
                low: "low";
                medium: "medium";
                high: "high";
                critical: "critical";
            }>;
            state: z.ZodEnum<{
                new: "new";
                review_pending: "review_pending";
                reviewed: "reviewed";
                not_run: "not_run";
                passed: "passed";
                failed: "failed";
                blocked: "blocked";
                skipped: "skipped";
            }>;
            test_case_type: z.ZodEnum<{
                acceptance: "acceptance";
                accessibility: "accessibility";
                compatibility: "compatibility";
                destructive: "destructive";
                functional: "functional";
                other: "other";
                performance: "performance";
                regression: "regression";
                security: "security";
                smoke_sanity: "smoke_sanity";
                usability: "usability";
            }>;
            template: z.ZodEnum<{
                test_case: "test_case";
                test_case_bdd: "test_case_bdd";
            }>;
            feature: z.ZodNullable<z.ZodString>;
            scenario: z.ZodNullable<z.ZodString>;
            background: z.ZodNullable<z.ZodString>;
            automation_status: z.ZodEnum<{
                not_automated: "not_automated";
                automated: "automated";
                in_progress: "in_progress";
                obsolete: "obsolete";
            }>;
            custom_fields: z.ZodNullable<z.ZodRecord<z.ZodString, z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
            issues: z.ZodNullable<z.ZodArray<z.ZodType<JsonValue, unknown, z.core.$ZodTypeInternals<JsonValue, unknown>>>>;
            owner_id: z.ZodNullable<z.ZodString>;
            created_by: z.ZodString;
            last_updated_by: z.ZodNullable<z.ZodString>;
            version: z.ZodNumber;
            created_at: z.ZodNullable<z.ZodString>;
            updated_at: z.ZodNullable<z.ZodString>;
            steps: z.ZodArray<z.ZodObject<{
                id: z.ZodString;
                step_number: z.ZodNumber;
                action: z.ZodString;
                expected_result: z.ZodNullable<z.ZodString>;
            }, z.core.$strict>>;
            tags: z.ZodArray<z.ZodString>;
        }, z.core.$strict>;
    }, z.core.$strict>;
    view: z.ZodType<TestcaseView, unknown, z.core.$ZodTypeInternals<TestcaseView, unknown>>;
}, z.core.$strict>, z.ZodObject<{
    seq: z.ZodNumber;
    projectionKey: z.ZodLiteral<"testcase">;
    stateVersion: z.ZodLiteral<1>;
}, z.core.$strict>>, z.ZodObject<{
    sessionId: z.ZodString;
}, z.core.$strict>>;
export type TestcaseDomainEnvelope = z.infer<typeof domainEnvelopeWithVersionSchema>;
export declare function createSessionObservation(meta: TestcaseOperationMeta, seq: number): TestcaseSessionObservation;
export declare function createDomainEnvelope(meta: TestcaseOperationMeta, sessionId: string, seq: number): TestcaseDomainEnvelope;
export declare const domainAckSchema: z.ZodObject<{
    protocol: z.ZodLiteral<"testlab.domain.v1">;
    accepted: z.ZodLiteral<true>;
    runId: z.ZodString;
    sessionId: z.ZodString;
    seq: z.ZodNumber;
}, z.core.$strict>;
export type TestcaseDomainAck = z.infer<typeof domainAckSchema>;
export interface ExecutionIdentity {
    readonly callId: string;
    readonly rootCallId: string;
    readonly sessionId: string;
    readonly signal: AbortSignal;
}
export declare function canonicalJson(value: unknown): string;
/** Host-facing diagnostics; its concrete logger is supplied by the engine adapter. */
export type TestcaseDiagnostics = (message: string) => void;
//# sourceMappingURL=contracts.d.ts.map
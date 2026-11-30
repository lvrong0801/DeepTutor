import { type SessionRuntimeBinding, type TestcaseProjectionState, type TestcaseSummaryView } from './contracts.ts';
import type { TestcasePersistedEvent } from './ports.ts';
export declare const EMPTY_TESTCASE_STATE: TestcaseProjectionState;
export declare function emptyTestcaseState(): TestcaseProjectionState;
/** Stable, synchronous fold. A real DSH adapter supplies committed observations. */
export declare function foldTestcaseEvent(state: TestcaseProjectionState, event: TestcasePersistedEvent, binding?: SessionRuntimeBinding): TestcaseProjectionState;
/** Serializable definition vocabulary; only DSH registration consumes it as a native definition. */
export declare const testcaseProjectionDefinition: {
    key: "testcase";
    stateVersion: number;
    stateSchema: import("zod").ZodObject<{
        schema: import("zod").ZodLiteral<"testcase/chat-turn.v1">;
        latestSaved: import("zod").ZodNullable<import("zod").ZodObject<{
            id: import("zod").ZodString;
            identifier: import("zod").ZodString;
            project_id: import("zod").ZodString;
            folder_id: import("zod").ZodNullable<import("zod").ZodString>;
            name: import("zod").ZodString;
            description: import("zod").ZodNullable<import("zod").ZodString>;
            preconditions: import("zod").ZodNullable<import("zod").ZodString>;
            priority: import("zod").ZodEnum<{
                low: "low";
                medium: "medium";
                high: "high";
                critical: "critical";
            }>;
            state: import("zod").ZodEnum<{
                new: "new";
                review_pending: "review_pending";
                reviewed: "reviewed";
                not_run: "not_run";
                passed: "passed";
                failed: "failed";
                blocked: "blocked";
                skipped: "skipped";
            }>;
            test_case_type: import("zod").ZodEnum<{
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
            template: import("zod").ZodEnum<{
                test_case: "test_case";
                test_case_bdd: "test_case_bdd";
            }>;
            feature: import("zod").ZodNullable<import("zod").ZodString>;
            scenario: import("zod").ZodNullable<import("zod").ZodString>;
            background: import("zod").ZodNullable<import("zod").ZodString>;
            automation_status: import("zod").ZodEnum<{
                not_automated: "not_automated";
                automated: "automated";
                in_progress: "in_progress";
                obsolete: "obsolete";
            }>;
            custom_fields: import("zod").ZodNullable<import("zod").ZodRecord<import("zod").ZodString, import("zod").ZodType<import("./contracts.ts").JsonValue, unknown, import("zod/v4/core").$ZodTypeInternals<import("./contracts.ts").JsonValue, unknown>>>>;
            issues: import("zod").ZodNullable<import("zod").ZodArray<import("zod").ZodType<import("./contracts.ts").JsonValue, unknown, import("zod/v4/core").$ZodTypeInternals<import("./contracts.ts").JsonValue, unknown>>>>;
            owner_id: import("zod").ZodNullable<import("zod").ZodString>;
            created_by: import("zod").ZodString;
            last_updated_by: import("zod").ZodNullable<import("zod").ZodString>;
            version: import("zod").ZodNumber;
            created_at: import("zod").ZodNullable<import("zod").ZodString>;
            updated_at: import("zod").ZodNullable<import("zod").ZodString>;
            steps: import("zod").ZodArray<import("zod").ZodObject<{
                id: import("zod").ZodString;
                step_number: import("zod").ZodNumber;
                action: import("zod").ZodString;
                expected_result: import("zod").ZodNullable<import("zod").ZodString>;
            }, import("zod/v4/core").$strict>>;
            tags: import("zod").ZodArray<import("zod").ZodString>;
        }, import("zod/v4/core").$strict>>;
        records: import("zod").ZodArray<import("zod").ZodType<import("./contracts.ts").TestcaseOperationRecord, unknown, import("zod/v4/core").$ZodTypeInternals<import("./contracts.ts").TestcaseOperationRecord, unknown>>>;
        counts: import("zod").ZodObject<{
            reads: import("zod").ZodNumber;
            saves: import("zod").ZodNumber;
        }, import("zod/v4/core").$strict>;
    }, import("zod/v4/core").$strict>;
    init: typeof emptyTestcaseState;
    apply: typeof foldTestcaseEvent;
    wire: {
        viewSchema: import("zod").ZodObject<{
            latestSaved: import("zod").ZodNullable<import("zod").ZodObject<{
                id: import("zod").ZodString;
                identifier: import("zod").ZodString;
                project_id: import("zod").ZodString;
                folder_id: import("zod").ZodNullable<import("zod").ZodString>;
                name: import("zod").ZodString;
                description: import("zod").ZodNullable<import("zod").ZodString>;
                preconditions: import("zod").ZodNullable<import("zod").ZodString>;
                priority: import("zod").ZodEnum<{
                    low: "low";
                    medium: "medium";
                    high: "high";
                    critical: "critical";
                }>;
                state: import("zod").ZodEnum<{
                    new: "new";
                    review_pending: "review_pending";
                    reviewed: "reviewed";
                    not_run: "not_run";
                    passed: "passed";
                    failed: "failed";
                    blocked: "blocked";
                    skipped: "skipped";
                }>;
                test_case_type: import("zod").ZodEnum<{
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
                template: import("zod").ZodEnum<{
                    test_case: "test_case";
                    test_case_bdd: "test_case_bdd";
                }>;
                feature: import("zod").ZodNullable<import("zod").ZodString>;
                scenario: import("zod").ZodNullable<import("zod").ZodString>;
                background: import("zod").ZodNullable<import("zod").ZodString>;
                automation_status: import("zod").ZodEnum<{
                    not_automated: "not_automated";
                    automated: "automated";
                    in_progress: "in_progress";
                    obsolete: "obsolete";
                }>;
                custom_fields: import("zod").ZodNullable<import("zod").ZodRecord<import("zod").ZodString, import("zod").ZodType<import("./contracts.ts").JsonValue, unknown, import("zod/v4/core").$ZodTypeInternals<import("./contracts.ts").JsonValue, unknown>>>>;
                issues: import("zod").ZodNullable<import("zod").ZodArray<import("zod").ZodType<import("./contracts.ts").JsonValue, unknown, import("zod/v4/core").$ZodTypeInternals<import("./contracts.ts").JsonValue, unknown>>>>;
                owner_id: import("zod").ZodNullable<import("zod").ZodString>;
                created_by: import("zod").ZodString;
                last_updated_by: import("zod").ZodNullable<import("zod").ZodString>;
                version: import("zod").ZodNumber;
                created_at: import("zod").ZodNullable<import("zod").ZodString>;
                updated_at: import("zod").ZodNullable<import("zod").ZodString>;
                steps: import("zod").ZodArray<import("zod").ZodObject<{
                    id: import("zod").ZodString;
                    step_number: import("zod").ZodNumber;
                    action: import("zod").ZodString;
                    expected_result: import("zod").ZodNullable<import("zod").ZodString>;
                }, import("zod/v4/core").$strict>>;
                tags: import("zod").ZodArray<import("zod").ZodString>;
            }, import("zod/v4/core").$strict>>;
            counts: import("zod").ZodObject<{
                reads: import("zod").ZodNumber;
                saves: import("zod").ZodNumber;
            }, import("zod/v4/core").$strict>;
        }, import("zod/v4/core").$strict>;
        view: (state: TestcaseProjectionState) => TestcaseSummaryView;
    };
};
export interface ProjectionCheckpointRow {
    readonly ver: number;
    readonly seq: number;
    readonly val: unknown;
}
/** Same serialized checkpoint/watermark data, without changing provider or Host contracts. */
export type ProjectionCheckpoint = Record<string, ProjectionCheckpointRow>;
export interface ProjectionSnapshot {
    readonly asOfSeq: number;
    readonly values: {
        testcase?: TestcaseSummaryView;
    };
}
export declare function boundTestcaseProjectionDefinition(binding: SessionRuntimeBinding): typeof testcaseProjectionDefinition;
export declare function projectPersistedEvents(events: readonly TestcasePersistedEvent[], binding: SessionRuntimeBinding): TestcaseProjectionState;
//# sourceMappingURL=projection.d.ts.map
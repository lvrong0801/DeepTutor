import { TestcaseDomainError, type ProviderErrorCode, type SessionRuntimeBinding, type TestCaseDto, type TestcaseOperation } from './contracts.ts';
export declare class ProviderTransportError extends TestcaseDomainError {
    readonly writeOutcomeUnknown: boolean;
    constructor(code: ProviderErrorCode, message: string, writeOutcomeUnknown?: boolean);
}
export interface ProviderClientOptions {
    readonly endpoint: string;
    readonly requestTimeoutMs: number;
    readonly reconciliationTimeoutMs: number;
    readonly authorize: (operation: TestcaseOperation) => Promise<{
        authorization: string;
    }>;
    readonly fetch: typeof fetch;
}
export interface ProviderSuccess {
    readonly outcome: 'committed';
    readonly testCase: TestCaseDto;
}
export type UnresolvedOutcome = 'pending' | 'unknown';
export declare function deterministicOperationKey(runId: string, rootCallId: string, operation: TestcaseOperation, args: unknown): string;
/** HTTP transport for the platform's separately authenticated, operation-scoped Provider. */
export declare class TestcaseProviderClient {
    #private;
    constructor(options: ProviderClientOptions);
    execute(binding: SessionRuntimeBinding, operation: TestcaseOperation, args: unknown, identity: {
        callId: string;
        rootCallId: string;
        signal: AbortSignal;
    }): Promise<ProviderSuccess>;
}
//# sourceMappingURL=provider-client.d.ts.map
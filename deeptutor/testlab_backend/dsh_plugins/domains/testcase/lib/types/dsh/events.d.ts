import type { SessionEvent } from '@deepseek-ai/dsh-session';
import type { ToolRunContext } from '@deepseek-ai/dsh-tools';
import { TestcaseDomainError, type ExecutionIdentity, type SessionRuntimeBinding, type TestcaseDomainEnvelope, type TestcaseSessionObservation } from '../contracts.ts';
import type { TestcaseReplayPort } from '../ports.ts';
/** One native-event parser, shared by live projection, live Bridge and persisted recovery. */
export declare function committedObservation(event: SessionEvent, options: {
    readonly sessionId: string;
    readonly runId?: string;
}): {
    readonly envelope?: TestcaseDomainEnvelope;
    readonly error?: TestcaseDomainError;
};
export declare function committedObservation(event: SessionEvent, options?: {
    readonly runId?: string;
}): {
    readonly envelope?: TestcaseSessionObservation;
    readonly error?: TestcaseDomainError;
};
export declare function committedToolResult(event: SessionEvent, sessionId: string, runId: string): TestcaseDomainEnvelope | undefined;
export declare function executionIdentity(exec: ToolRunContext): ExecutionIdentity;
/** Preserve native persisted events at the handle; only Bridge consumes this narrower view. */
export declare function bindTestcaseReplay(handle: Pick<{
    read(offset?: number, limit?: number): Promise<{
        events: readonly SessionEvent[];
    }>;
}, 'read'>, binding: SessionRuntimeBinding): TestcaseReplayPort;
declare module '@deepseek-ai/dsh-session-projection' {
    interface SessionProjectionMap {
        testcase: import('../contracts.ts').TestcaseSummaryView;
    }
    interface SessionProjectionStateMap {
        testcase: import('../contracts.ts').TestcaseProjectionState;
    }
}
//# sourceMappingURL=events.d.ts.map
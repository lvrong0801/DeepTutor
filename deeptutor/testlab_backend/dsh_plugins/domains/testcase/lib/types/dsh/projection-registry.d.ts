import type { Context } from '@deepseek-ai/cordis';
import { type ProjectionCheckpoint, type ProjectionSnapshot } from '@deepseek-ai/dsh-session-projection';
import { SessionLogOffset, type Session, type SessionEvent } from '@deepseek-ai/dsh-session';
import type { SessionHandle } from '@deepseek-ai/dsh-session-persistence';
import { type SessionRuntimeBinding, type TestcaseProjectionState } from '../contracts.ts';
/** Only this engine adapter interprets DSH's native Session event vocabulary. */
export declare function foldDshTestcaseEvent(state: TestcaseProjectionState, event: SessionEvent, binding?: SessionRuntimeBinding): TestcaseProjectionState;
export declare function registerTestcaseProjection(ctx: Context, binding?: SessionRuntimeBinding): {
    stateOf(session: Session): TestcaseProjectionState | undefined;
    dispose(): void;
};
export interface RestoredTestcaseProjection {
    state: TestcaseProjectionState;
    checkpoint: ProjectionCheckpoint;
    snapshot: ProjectionSnapshot;
    replay: {
        floor: ReturnType<typeof SessionLogOffset>;
        events: readonly SessionEvent[];
    };
}
/** Exact official SessionHandle + checkpoint + tail semantics from this DSH baseline. */
export declare function restoreTestcaseProjection(parent: Context, handle: Pick<SessionHandle, 'read' | 'header' | 'inheritedEventCount'>, binding: SessionRuntimeBinding, checkpoint?: ProjectionCheckpoint): Promise<RestoredTestcaseProjection>;
//# sourceMappingURL=projection-registry.d.ts.map
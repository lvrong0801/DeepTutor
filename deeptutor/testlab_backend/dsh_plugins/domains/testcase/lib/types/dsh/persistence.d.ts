import type { SessionHandle } from '@deepseek-ai/dsh-session-persistence';
import type { SessionRuntimeBinding } from '../contracts.ts';
import { readPersistedBridgeTail as readPersistedPortTail } from '../bridge.ts';
export { bindTestcaseReplay } from './events.ts';
/** A version-sensitive SessionHandle at this boundary; pure tail folding is below it. */
export declare function readPersistedBridgeTail(handle: Pick<SessionHandle, 'read' | 'close'>, binding: SessionRuntimeBinding, offset?: number, limit?: number): Promise<ReturnType<typeof readPersistedPortTail>>;
//# sourceMappingURL=persistence.d.ts.map
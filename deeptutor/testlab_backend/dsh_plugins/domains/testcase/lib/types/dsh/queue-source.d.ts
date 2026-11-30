import type { Context } from '@deepseek-ai/cordis';
import type { Agent } from '@deepseek-ai/dsh-agent';
import type { SessionRuntimeBinding } from '../contracts.ts';
import type { SerialBridgeQueue } from '../bridge.ts';
/** Keep Agent listeners out of the queue's stable event/ack algorithm. */
export declare function createTestcaseEventSource(owner: Context, agent: Agent, binding: SessionRuntimeBinding, queue: SerialBridgeQueue): () => void;
//# sourceMappingURL=queue-source.d.ts.map
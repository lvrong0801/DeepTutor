import type { Context } from '@deepseek-ai/cordis';
import type { Agent } from '@deepseek-ai/dsh-agent';
import type { SessionRuntimeBinding, TestcaseDomainEnvelope } from '../contracts.ts';
/** Native committed-event subscription; queue ordering is engine-neutral. */
export declare function createLiveTestcaseEventStream(owner: Context, agent: Agent, binding: SessionRuntimeBinding, sink: (envelope: TestcaseDomainEnvelope | Error) => void): () => void;
//# sourceMappingURL=live-session.d.ts.map
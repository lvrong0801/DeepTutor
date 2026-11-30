import { Context } from '@deepseek-ai/cordis';
import type { ProjectionCheckpoint } from '@deepseek-ai/dsh-session-projection';
import type { SessionHandle } from '@deepseek-ai/dsh-session-persistence';
import { type DomainConfig, type SessionRuntimeBinding } from '../contracts.ts';
export { registerTestcaseProjection, restoreTestcaseProjection } from './projection-registry.ts';
export { readPersistedBridgeTail } from './persistence.ts';
export { bindTestcaseReplay, committedToolResult, executionIdentity } from './events.ts';
export declare const name = "testlab-domain-testcase";
export declare const inject: readonly ["agents", "tools", "systemPrompt", "sessionProjections", "skills"];
export declare function validateDomainBinding(value: unknown): DomainConfig;
/** Engine-only AgentScope composition. Only native Agent Tokens own domain capabilities. */
export declare function apply(ctx: Context, rawConfig?: DomainConfig): Promise<void>;
export declare function readTestcaseSession(ctx: Context, binding: SessionRuntimeBinding): Promise<import('../contracts.ts').TestcaseProjectionState>;
export type { SessionHandle, ProjectionCheckpoint };
//# sourceMappingURL=runtime.d.ts.map